"""
Демо-данные подсчёта камерой для seed_test_data: сессии во всех состояниях
проверки и сверки с учётом.

Сессии проходят через те же сервисы, что и в работе (confirm, correct,
reject, сверка), поэтому журнал проверки, сверки и уведомления согласованы.
Повторный запуск ничего не дублирует: раздел пропускается, если у хозяйства
уже есть сессии подсчёта.

Сверка идёт на момент съёмки по истории записей (django-simple-history), а
демо-стадо вносится в момент посева. Чтобы сессии, снятые «несколько часов
назад», видели это стадо, история демо-животных хозяйства сдвигается на
HISTORY_SHIFT назад (порядок записей сохраняется). Это только для демо-данных.

Сценарии (целевая группа — первая группа овец):
  1. ожидает проверки — модель недосчитала одну голову;
  2. подтверждено без изменений — совпало с учётом;
  3. исправлено (пропуск) — после исправления совпало;
  4. отклонено — запись непригодна (туман);
  5. подтверждено, но расходится с учётом — открытая сверка и уведомление;
  6. ожидает проверки, эвристика вместо модели — помечено «демо».
"""
from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from apps.cameras.models import CameraDevice
from apps.core.models import Animal
from apps.core.services import group_animals
from apps.cv import services as cv_services
from apps.cv.models import (
    CountingCorrection,
    CountingSession,
    HeadcountReconciliation,
    ModelVersion,
)

HISTORY_SHIFT = timedelta(days=7)  # больше самой ранней демо-сессии (78 ч назад)

TEXT = {
    "camera": ("Камера у ворот загона", "Pen gate camera"),
    "missed": ("Две овцы прошли вплотную, модель засчитала одну.", "Two sheep passed side by side; the model counted one."),
    "fog": ("Утренний туман: животных на записи не различить.", "Morning fog: animals cannot be told apart in the recording."),
    "ok": ("Сверено по записи.", "Checked against the recording."),
}


def _t(cmd, key):
    ru, en = TEXT[key]
    return en if cmd.language == "en" else ru


def seed_counting(cmd, *, users, groups):
    """Точка входа из seed_test_data._seed()."""
    cmd.stdout.write("\n--- Подсчёт камерой ---")
    tenant = cmd.tenant
    if CountingSession.objects.filter(tenant=tenant).exists():
        cmd.stdout.write("  Сессии подсчёта уже есть, пропуск")
        return
    group = next((g for g in groups.values() if g.species.code == "sheep" and group_animals(g).exists()), None)
    if group is None:
        cmd.stdout.write("  Нет группы овец с животными, пропуск")
        return
    operator = users.get("zootech")
    reviewer = users.get("owner") or users.get("admin")
    camera, _ = CameraDevice.objects.get_or_create(
        tenant=tenant, name=_t(cmd, "camera"), defaults={"kind": CameraDevice.Kind.MOCK})
    model, _ = ModelVersion.objects.get_or_create(
        tenant=tenant, name="yolo11n-sheep", version="demo",
        defaults={"task": ModelVersion.Task.DETECTION, "framework": "onnx",
                  "config_json": {"output_format": "yolo", "keep_classes": [0], "class_names": {"0": "sheep"}}})
    expected = group_animals(group).count()
    Animal.history.filter(tenant_id=tenant.id).update(history_date=F("history_date") - HISTORY_SHIFT)
    now = timezone.now()

    def session(raw_in, hours_ago, *, kind=CountingSession.DetectorKind.MODEL):
        requested = now - timedelta(hours=hours_ago)
        return CountingSession.objects.create(
            tenant=tenant, camera=camera, species=group.species, target_group=group, operator=operator,
            direction=CountingSession.Direction.INTO_PEN, status=CountingSession.Status.AWAITING_REVIEW,
            zone_config={"line": [[0, 540], [1440, 540]]}, raw_count_in=raw_in, raw_count_out=0,
            confidence=0.71 if kind == CountingSession.DetectorKind.HEURISTIC else 0.86,
            started_at=requested - timedelta(minutes=3), finished_at=requested, review_requested_at=requested,
            detector_kind=kind, model_version=model if kind == CountingSession.DetectorKind.MODEL else None,
            pipeline_params={"detector": kind, "min_score": 0.25, "keep_classes": [0], "direction_mode": "into_pen",
                             "tracker": {"kind": "iou_greedy", "iou_threshold": 0.3, "max_missing_frames": 5},
                             "zone": {"kind": "line", "line": [[0, 540], [1440, 540]]},
                             "min_track_length": 3, "cooldown_frames": 15})

    session(max(0, expected - 1), 2)
    cv_services.confirm_counting_session(counting_session=session(expected, 30), user=reviewer, note=_t(cmd, "ok"))
    cv_services.apply_counting_correction(
        counting_session=session(max(0, expected - 2), 54), after_in=expected, after_out=0,
        reason=CountingCorrection.Reason.MISSED, user=reviewer, note=_t(cmd, "missed"))
    cv_services.reject_counting_session(counting_session=session(3, 78), user=reviewer, note=_t(cmd, "fog"))
    cv_services.confirm_counting_session(counting_session=session(expected + 2, 6), user=reviewer)
    session(expected + 4, 1, kind=CountingSession.DetectorKind.HEURISTIC)

    cmd.stdout.write(
        f"  + 6 сессий подсчёта (группа «{group.name}», по учёту {expected}); "
        f"открытых сверок: {HeadcountReconciliation.objects.filter(tenant=tenant, status='open').count()}")


def flush_models():
    """Модели раздела для --flush (сначала зависимые)."""
    return [
        (HeadcountReconciliation, "Сверки поголовья"),
        (CountingCorrection, "Решения проверки подсчёта"),
        (CountingSession, "Сессии подсчёта"),
    ]
