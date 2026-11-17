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

from django.db import transaction
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from .models import (
    CountingCorrection,
    CountingEvent,
    CountingSession,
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

    line = None
    cfg = counting_session.zone_config or {}
    if "line" in cfg and isinstance(cfg["line"], list) and len(cfg["line"]) == 2:
        p1, p2 = cfg["line"]
        line = ((float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1])))

    direction_mode = "into_pen"
    if counting_session.direction == CountingSession.Direction.OUT_OF_PEN:
        direction_mode = "out_of_pen"

    detector = get_detector(model_version)
    pipeline = CountingPipeline(detector=detector, line=line, direction_mode=direction_mode)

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
    counting_session.model_version = model_version
    counting_session.save(update_fields=["status", "started_at", "model_version"])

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
                occurred_at=dj_tz.now(),
            )

    duration_s = time.monotonic() - started
    counting_session.raw_count_in = pipeline.raw_count_in
    counting_session.raw_count_out = pipeline.raw_count_out
    counting_session.confidence = pipeline.average_confidence
    counting_session.status = CountingSession.Status.AWAITING_REVIEW
    counting_session.finished_at = dj_tz.now()
    counting_session.save(update_fields=[
        "raw_count_in", "raw_count_out", "confidence",
        "status", "finished_at", "updated_at",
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
    Применить ручную корректировку к результату подсчёта.

    После корректировки counting_session.corrected_count_* обновляется.
    Сохраняется CountingCorrection как audit trail.
    """
    if counting_session.tenant_id != user.tenant_id:
        raise PermissionError(gettext("Корректировка чужого хозяйства запрещена."))
    if after_in < 0 or after_out < 0:
        raise ValueError(gettext("Количество не может быть отрицательным."))

    before_in = counting_session.effective_count_in
    before_out = counting_session.effective_count_out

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
    counting_session.corrected_count_in = after_in
    counting_session.corrected_count_out = after_out
    counting_session.reviewer = user
    counting_session.status = CountingSession.Status.COMPLETED
    counting_session.save(update_fields=[
        "corrected_count_in", "corrected_count_out", "reviewer", "status", "updated_at",
    ])
    return correction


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
    # depth / point_cloud при наличии — TODO будущее расширение для health.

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
                status=CountingSession.Status.RUNNING,
                started_at=dj_tz.now(),
                model_version=uv.model_version,
                operator=uv.uploaded_by,
                notes=gettext("Создана автоматически для загруженного видео {id}.").format(id=uv.id),
            )
            uv.counting_session = cs
            uv.save(update_fields=["counting_session", "updated_at"])

        detector = get_detector(uv.model_version)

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
            direction_mode=("out_of_pen" if uv.direction == CountingSession.Direction.OUT_OF_PEN else "into_pen"),
            difficult_callback=_callback,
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
            # Получить детекции через тот же pipeline (детектор там же).
            # Для overlay сохраним список боксов до того, как pipeline их «съест» в треки.
            dets_all = detector.detect(rgb)
            if render_overlay:
                detections_per_frame[frame_idx] = dets_all
            if dets_all:
                # Считаем confidence для итоговой статистики.
                top = max((d.score for d in dets_all), default=0.0)
                score_sum += top
                score_n += 1
            # Один шаг pipeline — но мы уже получили dets_all снаружи, поэтому
            # просто запустим pipeline.step (он внутри сам вызовет detector.detect).
            # Это даёт двойную работу для overlay-режима — терпимо для offline-batch.
            ev_list = pipeline.step(rgb, frame_idx)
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
        cs.save(update_fields=[
            "raw_count_in", "raw_count_out", "confidence",
            "status", "finished_at", "updated_at",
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
