"""
Сервисы apps.cv — оркестрация CV-операций.

Содержит:
    1. run_counting_on_capture / run_counting_on_session — запустить counting
       pipeline для одного RGB-кадра или последовательности.
    2. apply_counting_correction — ручная корректировка raw_count, audit trail.
    3. score_health_from_capture — оценить состояние (1-5) по RGB и опционально
       depth/point_cloud.
    4. override_health_assessment — manual override.
    5. process_uploaded_video — полный цикл «загруженное видео → счёт + отчёт».

Все методы tenant-safe.
"""
from __future__ import annotations

import io
import logging
import time

from django.conf import settings as dj_settings
from django.db import transaction
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from apps.accounts.services import log_action

from .models import (
    CountingCorrection,
    CountingEvent,
    CountingSession,
    HeadcountReconciliation,
    HealthAssessment,
    HealthAssessmentEvidence,
    InferenceRun,
    ModelVersion,
)
from .pipelines.counting import CountingPipeline, get_detector
from .pipelines.health_scoring import get_scorer

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Counting
# ---------------------------------------------------------------------------
def _load_rgb_from_capture(capture):
    from apps.cameras import storage

    if not capture.file_path:
        return None
    try:
        import numpy as np
        from PIL import Image
        data = storage.read_bytes(capture.file_path)
        img = Image.open(__import__("io").BytesIO(data))
        if img.mode != "RGB":
            img = img.convert("RGB")
        return np.asarray(img)
    except Exception as exc:
        logger.warning("Failed to load RGB from %s: %s", capture.file_path, exc)
        return None


def direction_mode_for(direction: str) -> str:
    """Ориентация линии для пайплайна.

    Оба направления пайплайн считает всегда (raw_count_in и raw_count_out);
    режим задаёт только, какой переход называть «вошло». Для «В загон» и
    «Двухсторонний счёт» «вошло» — переход в сторону загона.
    """
    return "out_of_pen" if direction == CountingSession.Direction.OUT_OF_PEN else "into_pen"


def keep_classes_for(model_version) -> list:
    """Классы детектора, которые считаются животными (ModelVersion.config_json["keep_classes"])."""
    if model_version is None:
        return []
    return list((model_version.config_json or {}).get("keep_classes") or [])


def software_versions() -> dict:
    """Версии АСТРА и библиотек, от которых зависит результат подсчёта."""
    from importlib import metadata

    from django.conf import settings as dj_settings

    versions = {"astra": dj_settings.SPECTACULAR_SETTINGS.get("VERSION", "")}
    for dist in ("numpy", "onnxruntime", "opencv-python-headless", "pillow"):
        try:
            versions[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            versions[dist] = None
    return versions


def record_provenance(session: CountingSession, pipeline: CountingPipeline, model_version, **extra) -> None:
    """Записать в сессию, чем и с какими параметрами получен предварительный результат."""
    params = pipeline.params_snapshot()
    params.update(extra)
    params["model_version"] = str(model_version.id) if model_version is not None else None
    params["software"] = software_versions()
    session.pipeline_params = params
    session.detector_kind = (
        CountingSession.DetectorKind.HEURISTIC if params["detector"] == "heuristic"
        else CountingSession.DetectorKind.MODEL
    )


@transaction.atomic
def run_counting_on_session(
    *,
    counting_session: CountingSession,
    model_version: ModelVersion | None = None,
    frame_captures=None,
    save_events: bool = True,
) -> CountingSession:
    """
    Прогнать counting pipeline на последовательности кадров (Capture).

    frame_captures: list[Capture] — упорядоченные по time. Если None,
    берётся все RGB capture из session.camera_session отсортированные по
    captured_at.

    После прогона:
        - counting_session.raw_count_in/out обновлены.
        - CountingEvent создан для каждого пересечения линии.
        - counting_session.status → AWAITING_REVIEW.
    """
    if counting_session.status not in {CountingSession.Status.DRAFT, CountingSession.Status.RUNNING}:
        raise ValueError(gettext('Сессия в статусе {status} — запуск запрещён.').format(status=counting_session.status))

    detector = get_detector(model_version, candidate_score=dj_settings.CV_CANDIDATE_SCORE)
    pipeline = CountingPipeline(
        detector=detector,
        zone_config=counting_session.zone_config or {},
        direction_mode=direction_mode_for(counting_session.direction),
        keep_classes=keep_classes_for(model_version),
    )

    if frame_captures is None:
        from apps.cameras.models import Capture

        if counting_session.camera_session is None:
            raise ValueError(gettext("Нет привязанной сессии съёмки — нечего обрабатывать."))
        frame_captures = list(
            Capture.objects.filter(
                session=counting_session.camera_session,
                kind=Capture.Kind.RGB,
            ).order_by("captured_at")
        )

    counting_session.status = CountingSession.Status.RUNNING
    counting_session.started_at = counting_session.started_at or dj_tz.now()
    counting_session.recorded_at = counting_session.recorded_at or counting_session.started_at
    counting_session.model_version = model_version
    counting_session.save(update_fields=["status", "started_at", "recorded_at", "model_version"])

    started = time.monotonic()
    for idx, capture in enumerate(frame_captures):
        rgb = _load_rgb_from_capture(capture)
        if rgb is None:
            continue
        events = pipeline.step(rgb, idx)
        if not save_events:
            continue
        for ev in events:
            CountingEvent.objects.create(
                tenant=counting_session.tenant,
                session=counting_session,
                direction=(
                    CountingEvent.Direction.IN if ev.direction == "in"
                    else CountingEvent.Direction.OUT
                ),
                track_id=ev.track_id,
                confidence=ev.score,
                bbox_json={"bbox": list(ev.bbox)},
                frame_capture=capture,
                frame_index=idx,
                occurred_at=dj_tz.now(),
            )

    duration_s = time.monotonic() - started
    counting_session.raw_count_in = pipeline.raw_count_in
    counting_session.raw_count_out = pipeline.raw_count_out
    counting_session.confidence = pipeline.average_confidence
    counting_session.status = CountingSession.Status.AWAITING_REVIEW
    counting_session.finished_at = dj_tz.now()
    counting_session.review_requested_at = counting_session.finished_at
    record_provenance(counting_session, pipeline, model_version, frames=len(frame_captures))
    counting_session.save(update_fields=[
        "raw_count_in", "raw_count_out", "confidence",
        "status", "finished_at", "review_requested_at",
        "detector_kind", "pipeline_params", "updated_at",
    ])

    # Аудит-лог через InferenceRun.
    if model_version is not None:
        InferenceRun.objects.create(
            tenant=counting_session.tenant,
            model_version=model_version,
            session=counting_session.camera_session,
            status=InferenceRun.Status.SUCCESS,
            started_at=counting_session.started_at,
            finished_at=counting_session.finished_at,
            duration_ms=int(duration_s * 1000),
            result_json={
                "raw_count_in": pipeline.raw_count_in,
                "raw_count_out": pipeline.raw_count_out,
                "events_count": counting_session.events.count(),
                "frames_processed": len(frame_captures),
            },
        )

    return counting_session


@transaction.atomic
def apply_counting_correction(
    *,
    counting_session: CountingSession,
    after_in: int,
    after_out: int,
    reason: str,
    user,
    note: str = "",
    target_event: CountingEvent | None = None,
) -> CountingCorrection:
    """
    Решение проверки с указанием итоговых значений (исправление или повторное исправление).

    Разрешено для сессий «Ожидает проверки» и уже проверенных («Завершена»):
    каждое решение — новая неизменяемая запись CountingCorrection, предыдущие
    остаются в журнале. Решение «исправлено» или «подтверждено без изменений»
    определяется сравнением итоговых значений с сырыми.
    """
    counting_session = _lock_for_review(counting_session, user)
    if counting_session.status not in {CountingSession.Status.AWAITING_REVIEW, CountingSession.Status.COMPLETED}:
        raise ValueError(gettext("Исправить можно только результат, ожидающий проверки или уже проверенный."))
    if after_in < 0 or after_out < 0:
        raise ValueError(gettext("Количество не может быть отрицательным."))

    before_in = counting_session.effective_count_in
    before_out = counting_session.effective_count_out
    if reason == CountingCorrection.Reason.CONFIRMED and (after_in, after_out) != (before_in, before_out):
        raise ValueError(gettext("Причина «Подтверждено без изменений» не подходит, если значения изменены."))
    if reason == CountingCorrection.Reason.CONFIRMED:
        _forbid_heuristic_confirmation(counting_session)
    if target_event is not None and target_event.session_id != counting_session.id:
        raise ValueError(gettext("Событие относится к другой сессии подсчёта."))

    correction = CountingCorrection.objects.create(
        tenant=counting_session.tenant,
        session=counting_session,
        target_event=target_event,
        before_count_in=before_in,
        before_count_out=before_out,
        after_count_in=after_in,
        after_count_out=after_out,
        reason=reason,
        note=note,
        corrected_by=user,
    )
    unchanged = (after_in, after_out) == (counting_session.raw_count_in, counting_session.raw_count_out)
    _finish_review(
        counting_session, user,
        outcome=(CountingSession.ReviewOutcome.CONFIRMED_UNCHANGED if unchanged
                 else CountingSession.ReviewOutcome.CORRECTED),
        note=note,
        after_in=after_in, after_out=after_out,
    )
    log_action(
        user, "counting_correct", object_type="CountingSession", object_id=counting_session.id,
        metadata={"before": [before_in, before_out], "after": [after_in, after_out], "reason": reason},
    )
    return correction


def _forbid_heuristic_confirmation(counting_session: CountingSession) -> None:
    """Число демонстрационного (эвристического) детектора не становится учётным само по себе.

    Проверяющий может отклонить такую сессию или ввести число, проверенное по
    видео (исправление), — тогда источник учётного значения — человек.
    """
    if counting_session.detector_kind == CountingSession.DetectorKind.HEURISTIC:
        raise ValueError(gettext(
            "Результат эвристического детектора нельзя подтвердить без изменений: "
            "введите число, проверенное по видео, или отклоните результат."
        ))


def _lock_for_review(counting_session: CountingSession, user) -> CountingSession:
    """Заблокировать сессию на время решения и проверить, может ли user её проверять."""
    if counting_session.tenant_id != user.tenant_id:
        raise PermissionError(gettext("Корректировка чужого хозяйства запрещена."))
    locked = CountingSession.objects.select_for_update().select_related("tenant").get(pk=counting_session.pk)
    if locked.tenant.require_independent_count_review and locked.operator_id == user.id:
        raise PermissionError(gettext(
            "В хозяйстве включена независимая проверка: результат подсчёта проверяет "
            "сотрудник, который не запускал эту сессию."
        ))
    return locked


def _finish_review(counting_session, user, *, outcome, note="", after_in=None, after_out=None):
    """Записать решение проверки в сессию."""
    fields = ["reviewer", "reviewed_at", "review_outcome", "review_note", "status", "updated_at"]
    if after_in is not None:
        counting_session.corrected_count_in = after_in
        counting_session.corrected_count_out = after_out
        fields += ["corrected_count_in", "corrected_count_out"]
    counting_session.reviewer = user
    counting_session.reviewed_at = dj_tz.now()
    counting_session.review_outcome = outcome
    counting_session.review_note = note
    counting_session.status = (
        CountingSession.Status.CANCELLED if outcome == CountingSession.ReviewOutcome.REJECTED
        else CountingSession.Status.COMPLETED
    )
    counting_session.save(update_fields=fields)
    # С поголовьем по учёту сравнивается только пересчёт всей группы: при перемещении
    # части животных через линию проходит не вся группа, и сверка дала бы ложное расхождение.
    if (
        counting_session.is_confirmed
        and counting_session.target_group_id
        and counting_session.purpose == CountingSession.Purpose.FULL_RECOUNT
    ):
        reconcile_with_registry(counting_session)


def recording_time(counting_session: CountingSession):
    """Когда животные проходили перед камерой: время съёмки, иначе начало или создание сессии."""
    return counting_session.recorded_at or counting_session.started_at or counting_session.created_at


def group_animals_at(group, at) -> list[dict]:
    """Животные, которые по учёту числились в группе в момент `at` (по истории записей).

    Правило то же, что у `group_animals`: текущая группа и статус из
    Animal.PRESENT_STATUSES. История — записи django-simple-history, то есть
    состояние учёта, внесённое к этому моменту.
    """
    from apps.core.models import Animal

    rows = (
        Animal.history.as_of(at)
        .filter(tenant_id=group.tenant_id, current_group_id=group.id, status__in=Animal.PRESENT_STATUSES)
        .order_by("inventory_number")
    )
    return [{"id": str(a.id), "inventory_number": a.inventory_number} for a in rows]


def observed_headcount(counting_session: CountingSession) -> int:
    """Сколько животных в группе по подтверждённому подсчёту (см. HeadcountReconciliation)."""
    return counting_session.observed_count


def reconcile_with_registry(counting_session: CountingSession) -> HeadcountReconciliation:
    """Сверить подтверждённый подсчёт с поголовьем целевой группы по учёту на момент съёмки.

    Поголовье берётся из истории записей животных на время съёмки
    (`recording_time`), а не на время решения: между проходом и проверкой
    видео группа могла измениться. Сколько животных вошло в группу или вышло
    из неё за это время, сохраняется подсказкой для проверяющего. Повторное
    исправление пересчитывает сверку; прошлые значения остаются в истории
    записи. Учёт не меняется.
    """
    from apps.core.services import group_animals

    group = counting_session.target_group
    assert group is not None  # вызывается только для сессий с целевой группой
    at = recording_time(counting_session)
    animals = group_animals_at(group, at)
    expected = len(animals)
    now_ids = {str(pk) for pk in group_animals(group).values_list("id", flat=True)}
    changed = len(now_ids ^ {a["id"] for a in animals})
    observed = observed_headcount(counting_session)
    discrepancy = observed - expected
    recon = HeadcountReconciliation.objects.filter(session=counting_session).first()
    if recon is None:
        recon = HeadcountReconciliation(tenant=counting_session.tenant, session=counting_session)
    recon.target_group = group
    recon.expected_count = expected
    recon.observed_count = observed
    recon.discrepancy = discrepancy
    recon.registry_snapshot = animals
    recon.snapshot_at = at
    recon.changed_since_recording = changed
    recon.status = HeadcountReconciliation.Status.MATCHED if discrepancy == 0 else HeadcountReconciliation.Status.OPEN
    recon.resolution = ""
    recon.resolution_note = ""
    recon.resolved_by = None
    recon.resolved_at = None
    recon.save()
    if recon.status == HeadcountReconciliation.Status.OPEN:
        _notify_discrepancy(recon)
    return recon


def _notify_discrepancy(recon: HeadcountReconciliation) -> None:
    """Сообщить зоотехникам, владельцу и администраторам о расхождении с учётом."""
    from apps.accounts.models import User
    from apps.notifications.models import Notification
    from apps.notifications.services import create_notification

    recipients = User.objects.filter(
        tenant=recon.tenant, is_active=True,
        role__in=[User.Role.OWNER, User.Role.ADMIN, User.Role.ZOOTECH],
    )
    group, observed, expected = recon.target_group.name, recon.observed_count, recon.expected_count
    for user in recipients:
        create_notification(
            user,
            lambda: gettext("Подсчёт камерой расходится с учётом: {group}").format(group=group),
            lambda: gettext(
                "По подтверждённому подсчёту в группе {observed}, по учёту {expected}. "
                "Проверьте перемещения и выбытия или отметьте ошибку подсчёта."
            ).format(observed=observed, expected=expected),
            notification_type=Notification.NotificationType.COUNT_DISCREPANCY,
            tenant=recon.tenant,
            object_type="HeadcountReconciliation",
            object_id=recon.id,
        )


@transaction.atomic
def resolve_reconciliation(
    *, reconciliation: HeadcountReconciliation, user, resolution: str, note: str = "",
    transfer_ids=(), culling_ids=(),
) -> HeadcountReconciliation:
    """Разобрать расхождение: связать события, исправившие учёт, или отметить ошибку подсчёта."""
    from apps.events.models import CullingDecision, TransferRecord

    if reconciliation.tenant_id != user.tenant_id:
        raise PermissionError(gettext("Сверка принадлежит другому хозяйству."))
    recon = HeadcountReconciliation.objects.select_for_update().get(pk=reconciliation.pk)
    if recon.status != HeadcountReconciliation.Status.OPEN:
        raise ValueError(gettext("Разобрать можно только открытое расхождение."))
    if resolution not in HeadcountReconciliation.Resolution.values:
        raise ValueError(gettext("Неизвестный способ разбора."))
    group = recon.target_group
    transfers = list(TransferRecord.objects.filter(pk__in=list(transfer_ids), tenant=recon.tenant))
    cullings = list(CullingDecision.objects.filter(pk__in=list(culling_ids), tenant=recon.tenant))
    if len(transfers) != len(set(transfer_ids)) or len(cullings) != len(set(culling_ids)):
        raise ValueError(gettext("Часть событий не найдена в учёте хозяйства."))
    if any(group.pk not in {t.from_group_id, t.to_group_id} for t in transfers):
        raise ValueError(gettext("Перемещение не касается группы этой сверки."))
    if resolution == HeadcountReconciliation.Resolution.REGISTRY_UPDATED and not (transfers or cullings):
        raise ValueError(gettext("Укажите события учёта, которыми исправлено расхождение."))
    if resolution != HeadcountReconciliation.Resolution.REGISTRY_UPDATED and not (note or "").strip():
        raise ValueError(gettext("Поясните, почему учёт не меняется."))
    recon.status = HeadcountReconciliation.Status.RESOLVED
    recon.resolution = resolution
    recon.resolution_note = (note or "").strip()
    recon.resolved_by = user
    recon.resolved_at = dj_tz.now()
    recon.save()
    recon.transfer_events.set(transfers)
    recon.culling_events.set(cullings)
    log_action(
        user, "headcount_reconciliation_resolve", object_type="HeadcountReconciliation", object_id=recon.id,
        metadata={
            "resolution": resolution,
            "transfers": [str(t.pk) for t in transfers],
            "cullings": [str(c.pk) for c in cullings],
        },
    )
    return recon


@transaction.atomic
def confirm_counting_session(*, counting_session: CountingSession, user, note: str = "") -> CountingCorrection:
    """Подтвердить предварительный результат без изменений: он становится учётным."""
    counting_session = _lock_for_review(counting_session, user)
    if counting_session.status != CountingSession.Status.AWAITING_REVIEW:
        raise ValueError(gettext("Подтвердить можно только результат, ожидающий проверки."))
    _forbid_heuristic_confirmation(counting_session)
    raw_in, raw_out = counting_session.raw_count_in, counting_session.raw_count_out
    correction = CountingCorrection.objects.create(
        tenant=counting_session.tenant,
        session=counting_session,
        before_count_in=raw_in,
        before_count_out=raw_out,
        after_count_in=raw_in,
        after_count_out=raw_out,
        reason=CountingCorrection.Reason.CONFIRMED,
        note=note,
        corrected_by=user,
    )
    _finish_review(
        counting_session, user,
        outcome=CountingSession.ReviewOutcome.CONFIRMED_UNCHANGED, note=note,
        after_in=raw_in, after_out=raw_out,
    )
    log_action(
        user, "counting_confirm", object_type="CountingSession", object_id=counting_session.id,
        metadata={"count": [raw_in, raw_out]},
    )
    return correction


@transaction.atomic
def reject_counting_session(*, counting_session: CountingSession, user, note: str) -> CountingSession:
    """Отклонить результат (непригодная запись, не та группа): в учёт он не попадает."""
    if not (note or "").strip():
        raise ValueError(gettext("Укажите, почему результат отклонён."))
    counting_session = _lock_for_review(counting_session, user)
    if counting_session.status != CountingSession.Status.AWAITING_REVIEW:
        raise ValueError(gettext("Отклонить можно только результат, ожидающий проверки."))
    _finish_review(counting_session, user, outcome=CountingSession.ReviewOutcome.REJECTED, note=note.strip())
    log_action(
        user, "counting_reject", object_type="CountingSession", object_id=counting_session.id,
        metadata={"note": note.strip()[:500]},
    )
    return counting_session


# ---------------------------------------------------------------------------
# Health scoring
# ---------------------------------------------------------------------------
@transaction.atomic
def score_health_from_capture(
    *,
    tenant,
    species,
    capture,
    animal=None,
    unknown_animal_ref: str = "",
    model_version: ModelVersion | None = None,
    reviewer=None,
    point_cloud=None,
) -> HealthAssessment:
    """Получить оценку 1..5 для одного снимка/облака."""
    if capture is not None and capture.tenant_id != tenant.id:
        raise PermissionError(gettext("Снимок принадлежит другому хозяйству."))
    if animal is not None and animal.tenant_id != tenant.id:
        raise PermissionError(gettext("Животное принадлежит другому хозяйству."))

    rgb = _load_rgb_from_capture(capture) if capture else None
    depth = None
    points = None
    # Глубина и облако точек здесь не используются: оценка идёт по RGB-кадру.

    scorer = get_scorer(model_version=model_version, species_code=species.code)
    result = scorer.score(rgb=rgb, depth=depth, points=points)

    source = (
        HealthAssessment.Source.MODEL
        if result.source == "model"
        else HealthAssessment.Source.BASELINE_HEURISTIC
    )

    inference_run = None
    if model_version is not None:
        inference_run = InferenceRun.objects.create(
            tenant=tenant,
            model_version=model_version,
            source_capture=capture,
            source_point_cloud=point_cloud,
            status=InferenceRun.Status.SUCCESS,
            started_at=dj_tz.now(),
            finished_at=dj_tz.now(),
            result_json={
                "score": result.score,
                "confidence": result.confidence,
                "explanation": result.explanation,
            },
        )

    assessment = HealthAssessment.objects.create(
        tenant=tenant,
        species=species,
        animal=animal,
        unknown_animal_ref=unknown_animal_ref,
        source_capture=capture,
        source_point_cloud=point_cloud,
        session=getattr(capture, "session", None) if capture else None,
        inference_run=inference_run,
        score=result.score,
        confidence=result.confidence,
        explanation=result.explanation,
        evidence_json={"items": result.evidence, "source_model": result.model_name},
        source=source,
        model_version=model_version,
        manual_override=False,
        reviewer=reviewer,
        assessed_at=dj_tz.now(),
    )
    for item in result.evidence:
        HealthAssessmentEvidence.objects.create(
            assessment=assessment,
            feature_code=item.get("feature_code", "")[:50],
            feature_label=item.get("feature_label", item.get("feature_code", ""))[:200],
            value_text=str(item.get("value_text", ""))[:200],
            value_numeric=item.get("value_numeric"),
            weight=item.get("weight"),
        )
    return assessment


@transaction.atomic
def override_health_assessment(
    *,
    parent: HealthAssessment,
    new_score: int,
    new_explanation: str,
    reviewer,
    reviewer_comment: str = "",
) -> HealthAssessment:
    """Создать ручную корректировку существующей оценки. Иммутабельно."""
    if not 1 <= new_score <= 5:
        raise ValueError(gettext("Оценка должна быть от 1 до 5."))
    if reviewer.tenant_id != parent.tenant_id:
        raise PermissionError(gettext("Нет доступа к другому хозяйству."))

    override = HealthAssessment.objects.create(
        tenant=parent.tenant,
        species=parent.species,
        animal=parent.animal,
        unknown_animal_ref=parent.unknown_animal_ref,
        source_capture=parent.source_capture,
        source_point_cloud=parent.source_point_cloud,
        session=parent.session,
        score=new_score,
        confidence=1.0,
        explanation=new_explanation,
        evidence_json={"override_of": str(parent.id)},
        source=HealthAssessment.Source.MANUAL_OVERRIDE,
        manual_override=True,
        parent_assessment=parent,
        reviewer=reviewer,
        reviewer_comment=reviewer_comment,
        assessed_at=dj_tz.now(),
    )
    # Помечаем старую оценку как неактуальную.
    HealthAssessment.objects.filter(pk=parent.pk).update(is_effective=False)
    return override


# ---------------------------------------------------------------------------
# UploadedVideo processing
# ---------------------------------------------------------------------------
def _save_difficult_frame(
    *,
    tenant,
    uploaded_video,
    counting_session,
    model_version,
    frame_index: int,
    rgb,
    detections,
    reason: str,
    confidence=None,
    timestamp_sec=None,
):
    """
    Создать DifficultFrame с превью. Failures проглатываются — не валим pipeline.
    """
    from django.core.files.base import ContentFile

    from .models import DifficultFrame

    try:
        df = DifficultFrame.objects.create(
            tenant=tenant,
            uploaded_video=uploaded_video,
            counting_session=counting_session,
            model_version=model_version,
            frame_index=frame_index,
            timestamp_sec=timestamp_sec,
            reason=reason,
            confidence=confidence,
            detections_json=[
                {
                    "bbox": list(d.bbox),
                    "score": float(d.score),
                    "class_id": int(d.class_id),
                    "class_name": d.class_name,
                }
                for d in (detections or [])
            ],
        )
        # Сохранить PNG-превью.
        if rgb is not None:
            try:
                from PIL import Image
                img = Image.fromarray(rgb)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                df.preview_image.save(f"{df.id}.png", ContentFile(buf.getvalue()), save=True)
            except Exception as exc:
                logger.warning("Не удалось сохранить preview difficult-frame: %s", exc)
        return df
    except Exception as exc:
        logger.warning("Не удалось создать DifficultFrame: %s", exc)
        return None


def process_uploaded_video(
    *,
    uploaded_video_id,
    render_overlay: bool = False,
    save_difficult_frames: bool = True,
    max_difficult_frames: int = 50,
):
    """
    Полный цикл обработки загруженного видео:

    1. Открыть файл → probe (fps, размер, длительность).
    2. Создать или взять CountingSession (нужна для FK CountingEvent + audit).
    3. Итерировать кадры с frame_skip → детектор → tracker → zone evaluator.
    4. Сохранять CountingEvent на каждое пересечение.
    5. Параллельно отмечать "спорные" кадры в DifficultFrame.
    6. Опционально — отрендерить overlay-видео.
    7. Сгенерировать CSV-отчёт.
    8. Обновить UploadedVideo.status / result_json / progress_pct.

    Возвращает обновлённый UploadedVideo. Все ошибки конвертируются в
    `status=FAILED` + error_message; пайплайн не должен бросать наружу.
    """
    import io  # noqa: F401  # used inside _save_difficult_frame nested helper

    from django.conf import settings as dj_settings

    from . import video_processing as vp
    from .models import (
        CountingEvent,
        CountingSession,
        InferenceRun,
        UploadedVideo,
    )
    from .pipelines.counting import CountingPipeline, get_detector

    uv = UploadedVideo.objects.select_related("tenant", "model_version", "species").get(pk=uploaded_video_id)
    if uv.status in (UploadedVideo.Status.COMPLETED, UploadedVideo.Status.CANCELLED):
        logger.info("Видео %s уже в терминальном статусе %s — пропуск", uv.id, uv.status)
        return uv

    uv.status = UploadedVideo.Status.EXTRACTING
    uv.started_at = dj_tz.now()
    uv.error_message = ""
    uv.save(update_fields=["status", "started_at", "error_message", "updated_at"])
    vp.report_progress(uv.id, pct=0, stage="open_video")

    file_path = uv.file.path  # абсолютный путь на диске

    try:
        meta = vp.probe_video(file_path)
        uv.fps = meta.fps or None
        uv.width = meta.width or None
        uv.height = meta.height or None
        uv.duration_sec = meta.duration_sec or None
        uv.save(update_fields=["fps", "width", "height", "duration_sec", "updated_at"])
        vp.report_progress(uv.id, pct=2, stage="probed", extra={"fps": meta.fps, "frames": meta.frame_count})

        # Counting session — создаётся под результат, привязка к species/camera опциональна.
        cs = uv.counting_session
        if cs is None:
            from apps.cameras.models import CameraDevice
            # camera обязателен по схеме: берём последнюю камеру хозяйства, а если
            # камер ещё нет (свежая установка) — неактивную виртуальную «камеру»
            # для загруженных файлов, одну на хозяйство.
            camera = (
                CameraDevice.objects.filter(tenant=uv.tenant).order_by("-created_at").first()
            )
            if camera is None:
                camera, _ = CameraDevice.objects.get_or_create(
                    tenant=uv.tenant,
                    serial_number="uploaded-videos",
                    defaults={
                        "name": gettext("Загруженные видео"),
                        "kind": CameraDevice.Kind.VIDEO_FILE,
                        "status": CameraDevice.Status.OFFLINE,
                        "is_active": False,
                    },
                )
            cs = CountingSession.objects.create(
                tenant=uv.tenant,
                camera=camera,
                species=uv.species or _fallback_species(uv.tenant),
                direction=uv.direction,
                zone_config=uv.zone_config or {},
                target_group=uv.target_group,
                purpose=uv.purpose,
                expected_count=uv.expected_count,
                recorded_at=uv.recorded_at or uv.created_at,
                status=CountingSession.Status.RUNNING,
                started_at=dj_tz.now(),
                model_version=uv.model_version,
                operator=uv.uploaded_by,
                notes=gettext("Создана автоматически для загруженного видео {id}.").format(id=uv.id),
            )
            uv.counting_session = cs
            uv.save(update_fields=["counting_session", "updated_at"])

        detector = get_detector(uv.model_version, candidate_score=dj_settings.CV_CANDIDATE_SCORE)

        # Difficult-frame callback с лимитом, чтобы не забить БД.
        df_count = {"n": 0}

        def _callback(frame_index, rgb, reason, detections):
            if not save_difficult_frames:
                return
            if df_count["n"] >= max_difficult_frames:
                return
            df_count["n"] += 1
            ts = (frame_index / meta.fps) if meta.fps else None
            _save_difficult_frame(
                tenant=uv.tenant,
                uploaded_video=uv,
                counting_session=cs,
                model_version=uv.model_version,
                frame_index=frame_index,
                rgb=rgb,
                detections=detections,
                reason=reason,
                confidence=max((d.score for d in (detections or [])), default=None),
                timestamp_sec=ts,
            )

        pipeline = CountingPipeline(
            detector=detector,
            zone_config=uv.zone_config or {},
            direction_mode=direction_mode_for(uv.direction),
            difficult_callback=_callback,
            keep_classes=keep_classes_for(uv.model_version),
        )

        uv.status = UploadedVideo.Status.INFERRING
        uv.save(update_fields=["status", "updated_at"])

        events_total = 0
        frames_processed = 0
        detections_per_frame: dict[int, list] = {}
        score_sum = 0.0
        score_n = 0
        confidence_sum = 0.0
        confidence_n = 0
        t0 = time.monotonic()
        last_progress_ts = 0.0
        last_live_ts = 0.0  # последняя запись live JPEG
        recent_events: list[dict] = []  # кольцевой буфер для UI (последние 8)
        media_root = getattr(dj_settings, "MEDIA_ROOT", "media")

        skip = max(1, uv.frame_skip or 1)
        for frame_idx, rgb in vp.iter_video_frames(file_path, frame_skip=skip):
            # Детектор вызывается один раз на кадр: те же детекции идут в overlay,
            # статистику и pipeline.step.
            dets_all = detector.detect(rgb)
            if render_overlay:
                # На видео с разметкой — только рамки, которые участвуют в подсчёте.
                detections_per_frame[frame_idx] = [d for d in dets_all if d.score >= pipeline.min_score]
            if dets_all:
                # Считаем confidence для итоговой статистики.
                top = max((d.score for d in dets_all), default=0.0)
                score_sum += top
                score_n += 1
            ev_list = pipeline.step(rgb, frame_idx, detections=dets_all)
            for ev in ev_list:
                CountingEvent.objects.create(
                    tenant=uv.tenant,
                    session=cs,
                    direction=(
                        CountingEvent.Direction.IN if ev.direction == "in"
                        else CountingEvent.Direction.OUT
                    ),
                    track_id=ev.track_id,
                    confidence=ev.score,
                    bbox_json={"bbox": list(ev.bbox)},
                    frame_index=frame_idx,
                    video_time_sec=(round(frame_idx / meta.fps, 3) if meta.fps else None),
                    occurred_at=dj_tz.now(),
                )
                events_total += 1
                confidence_sum += float(ev.score)
                confidence_n += 1
                recent_events.append({
                    "frame": frame_idx,
                    "track_id": ev.track_id,
                    "direction": ev.direction,
                    "confidence": round(float(ev.score), 3),
                })
                # держим только последние 8 для UI
                if len(recent_events) > 8:
                    recent_events = recent_events[-8:]

            frames_processed += 1
            now_mono = time.monotonic()

            # --- Live JPEG для UI (каждые ~300 мс) ---
            if (now_mono - last_live_ts) > 0.3:
                try:
                    fps_now = frames_processed / max(0.001, (now_mono - t0))
                    annotated = vp.render_live_overlay_bgr(
                        rgb=rgb,
                        detections=dets_all,
                        tracker=pipeline.tracker,
                        zone_evaluator=pipeline.zone,
                        counts={
                            "in": pipeline.raw_count_in,
                            "out": pipeline.raw_count_out,
                            "inside": pipeline.raw_count_in - pipeline.raw_count_out,
                            "events_total": events_total,
                        },
                        frame_index=frame_idx,
                        total_frames=meta.frame_count,
                        fps_now=fps_now,
                    )
                    if annotated is not None:
                        vp.write_live_preview_atomic(media_root, uv.id, annotated)
                except Exception as exc:
                    logger.warning("Live overlay write failed: %s", exc)
                last_live_ts = now_mono

            # Обновлять прогресс не чаще 1 раза в секунду.
            if meta.frame_count > 0 and (now_mono - last_progress_ts) > 1.0:
                pct = int(min(95, 5 + (frame_idx + 1) / meta.frame_count * 90))
                vp.report_progress(
                    uv.id, pct=pct, stage="inferring",
                    extra={
                        "frame": frame_idx,
                        "events": events_total,
                        "count_in": pipeline.raw_count_in,
                        "count_out": pipeline.raw_count_out,
                        "inside": pipeline.raw_count_in - pipeline.raw_count_out,
                        "recent_events": list(recent_events),
                        "live_preview": vp.live_preview_url_relative(uv.id),
                    },
                )
                uv.progress_pct = pct
                uv.save(update_fields=["progress_pct", "updated_at"])
                last_progress_ts = now_mono

        elapsed = time.monotonic() - t0
        fps_processed = (frames_processed / elapsed) if elapsed > 0 else 0.0

        # Финализируем CountingSession (как в run_counting_on_session).
        cs.raw_count_in = pipeline.raw_count_in
        cs.raw_count_out = pipeline.raw_count_out
        cs.confidence = pipeline.average_confidence
        cs.status = CountingSession.Status.AWAITING_REVIEW
        cs.finished_at = dj_tz.now()
        cs.review_requested_at = cs.finished_at
        record_provenance(
            cs, pipeline, uv.model_version,
            frames=frames_processed, frame_skip=skip, source_fps=meta.fps or None,
        )
        cs.save(update_fields=[
            "raw_count_in", "raw_count_out", "confidence",
            "status", "finished_at", "review_requested_at",
            "detector_kind", "pipeline_params", "updated_at",
        ])

        # CSV отчёт.
        from pathlib import Path
        media_root = Path(getattr(dj_settings, "MEDIA_ROOT", "media"))
        report_dir = media_root / "cv_reports" / str(uv.tenant_id) / str(uv.id)
        report_dir.mkdir(parents=True, exist_ok=True)
        csv_path = report_dir / "events.csv"
        try:
            vp.write_events_csv(cs.events.order_by("occurred_at"), str(csv_path))
            uv.report_csv_path = str(csv_path.relative_to(media_root)).replace("\\", "/")
        except Exception as exc:
            logger.warning("CSV report не создан: %s", exc)

        # Overlay-видео (опционально).
        if render_overlay:
            overlay_path = report_dir / "overlay.mp4"
            try:
                vp.report_progress(uv.id, pct=96, stage="overlay")
                vp.render_overlay_video(
                    source_path=file_path,
                    target_path=str(overlay_path),
                    detections_per_frame=detections_per_frame,
                    zone_config=uv.zone_config or {},
                    target_fps=meta.fps or 25.0,
                )
                uv.overlay_video_path = str(overlay_path.relative_to(media_root)).replace("\\", "/")
            except Exception as exc:
                logger.warning("Overlay video не создан: %s", exc)

        # Аудит-лог InferenceRun.
        if uv.model_version is not None:
            InferenceRun.objects.create(
                tenant=uv.tenant,
                model_version=uv.model_version,
                session=cs.camera_session,
                status=InferenceRun.Status.SUCCESS,
                started_at=uv.started_at,
                finished_at=dj_tz.now(),
                duration_ms=int(elapsed * 1000),
                input_params={"frame_skip": skip, "mode": uv.mode, "render_overlay": render_overlay},
                result_json={
                    "raw_count_in": pipeline.raw_count_in,
                    "raw_count_out": pipeline.raw_count_out,
                    "events": events_total,
                    "frames_processed": frames_processed,
                    "fps_processed": fps_processed,
                },
            )

        uv.status = UploadedVideo.Status.COMPLETED
        uv.progress_pct = 100
        uv.finished_at = dj_tz.now()
        uv.result_json = {
            "count_in": pipeline.raw_count_in,
            "count_out": pipeline.raw_count_out,
            "inside": pipeline.raw_count_in - pipeline.raw_count_out,
            "events_total": events_total,
            "frames_processed": frames_processed,
            "fps_processed": round(fps_processed, 2),
            "avg_confidence": round(pipeline.average_confidence, 3),
            "duration_sec": round(elapsed, 2),
            "difficult_frames": df_count["n"],
            "live_preview": vp.live_preview_url_relative(uv.id),
            "recent_events": list(recent_events),
        }
        uv.save(update_fields=[
            "status", "progress_pct", "finished_at",
            "result_json", "report_csv_path", "overlay_video_path", "updated_at",
        ])
        vp.report_progress(uv.id, pct=100, stage="completed", extra=uv.result_json)
        return uv

    except Exception as exc:
        logger.exception("process_uploaded_video failed for %s", uploaded_video_id)
        uv.status = UploadedVideo.Status.FAILED
        uv.error_message = str(exc)[:2000]
        uv.finished_at = dj_tz.now()
        uv.save(update_fields=["status", "error_message", "finished_at", "updated_at"])
        vp.report_progress(uv.id, pct=0, stage="failed", extra={"error": str(exc)[:200]})
        return uv


def _fallback_species(tenant):
    """Берёт первый Species в справочнике; если нет — создаёт МРС (sheep)."""
    from apps.core.models import Species

    sp = Species.objects.first()
    if sp is None:
        sp = Species.objects.create(code="sheep", name="МРС (овцы/козы)", name_en="Sheep and goats")
    return sp


__all__ = [
    "run_counting_on_session",
    "apply_counting_correction",
    "score_health_from_capture",
    "override_health_assessment",
    "process_uploaded_video",
]
