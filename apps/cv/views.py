"""API endpoints для apps.cv."""
from __future__ import annotations

import contextlib
import logging

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone as dj_tz
from django.utils.translation import gettext
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import TenantPermission, user_has_permission

from . import services
from .models import (
    CountingEvent,
    CountingSession,
    DifficultFrame,
    HeadcountReconciliation,
    HealthAssessment,
    InferenceRun,
    ModelVersion,
    UploadedVideo,
)
from .permissions import CvAccessPermission, CvAdminPermission
from .serializers import (
    ApplyCountingCorrectionSerializer,
    ConfirmCountingSerializer,
    CountingCorrectionSerializer,
    CountingEventSerializer,
    CountingSessionSerializer,
    DifficultFrameSerializer,
    HeadcountReconciliationSerializer,
    HealthAssessmentSerializer,
    InferenceRunSerializer,
    MarkReviewedSerializer,
    ModelVersionSerializer,
    OverrideHealthSerializer,
    RejectCountingSerializer,
    ResolveReconciliationSerializer,
    RunCountingSerializer,
    ScoreHealthSerializer,
    StartUploadedVideoSerializer,
    UploadedVideoCreateSerializer,
    UploadedVideoSerializer,
)

logger = logging.getLogger(__name__)


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


def _review_call(func, **kwargs):
    """Выполнить решение проверки; запрет правил — 400/403 с понятным текстом."""
    try:
        return func(**kwargs), None
    except PermissionError as exc:
        return None, Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
    except ValueError as exc:
        return None, Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class ModelVersionViewSet(viewsets.ModelViewSet):
    """
    Реестр моделей: общие модели (tenant пуст) и модели своего хозяйства.
    Дообученные модели другого хозяйства не видны. Модель, созданная
    через API, принадлежит хозяйству автора. Управляется admin/temp_admin.
    """

    serializer_class = ModelVersionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAdminPermission]

    def get_queryset(self):
        return ModelVersion.objects.visible_to(_tenant(self.request)).order_by("task", "-created_at")

    def perform_create(self, serializer):
        serializer.save(tenant=_tenant(self.request))

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        # Общая модель (tenant пуст) используется всеми хозяйствами сервера:
        # изменить или удалить её может только суперпользователь, как справочник пород.
        if obj.tenant_id is None and request.method in ("PUT", "PATCH", "DELETE") and not request.user.is_superuser:
            self.permission_denied(request, message=gettext("Изменять общую модель может только суперпользователь."))


class InferenceRunViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = InferenceRunSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return InferenceRun.objects.none()
        return InferenceRun.objects.filter(tenant=tenant).select_related("model_version").order_by("-created_at")


class CountingSessionViewSet(viewsets.ModelViewSet):
    serializer_class = CountingSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return CountingSession.objects.none()
        return CountingSession.objects.filter(tenant=tenant).select_related(
            "camera", "camera_session", "species", "location", "target_group",
        ).order_by("-created_at")

    def perform_create(self, serializer):
        serializer.save(tenant=_tenant(self.request), operator=self.request.user)

    @action(detail=True, methods=["post"], url_path="run")
    def run(self, request, pk=None):
        session = self.get_object()
        ser = RunCountingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        mv = None
        mv_id = ser.validated_data.get("model_version_id")
        if mv_id:
            mv = get_object_or_404(ModelVersion.objects.visible_to(_tenant(request)), pk=mv_id)
        services.run_counting_on_session(counting_session=session, model_version=mv)
        return Response(CountingSessionSerializer(session).data)

    @action(detail=True, methods=["post"], url_path="correct")
    def correct(self, request, pk=None):
        session = self.get_object()
        ser = ApplyCountingCorrectionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        te = ser.validated_data.get("target_event_id")
        target = None
        if te:
            target = get_object_or_404(CountingEvent, pk=te, session=session)
        correction, error = _review_call(
            services.apply_counting_correction,
            counting_session=session,
            after_in=ser.validated_data["after_count_in"],
            after_out=ser.validated_data["after_count_out"],
            reason=ser.validated_data["reason"],
            note=ser.validated_data.get("note", ""),
            user=request.user,
            target_event=target,
        )
        if error is not None:
            return error
        return Response(
            CountingCorrectionSerializer(correction).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="confirm")
    def confirm(self, request, pk=None):
        """Подтвердить предварительный результат без изменений."""
        session = self.get_object()
        ser = ConfirmCountingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        correction, error = _review_call(
            services.confirm_counting_session,
            counting_session=session, user=request.user, note=ser.validated_data["note"],
        )
        if error is not None:
            return error
        return Response(CountingCorrectionSerializer(correction).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="reject")
    def reject(self, request, pk=None):
        """Отклонить результат: в учёт он не попадает."""
        session = self.get_object()
        ser = RejectCountingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rejected, error = _review_call(
            services.reject_counting_session,
            counting_session=session, user=request.user, note=ser.validated_data["note"],
        )
        if error is not None:
            return error
        return Response(CountingSessionSerializer(rejected).data)

    @action(detail=True, methods=["get"], url_path="corrections")
    def corrections(self, request, pk=None):
        """Журнал решений проверки (неизменяемый)."""
        session = self.get_object()
        qs = session.corrections.select_related("corrected_by").order_by("created_at")
        return Response(CountingCorrectionSerializer(qs, many=True).data)

    @action(detail=True, methods=["get"], url_path="events")
    def events(self, request, pk=None):
        session = self.get_object()
        qs = session.events.order_by("occurred_at")
        return Response(CountingEventSerializer(qs, many=True).data)


class HeadcountReconciliationViewSet(viewsets.ReadOnlyModelViewSet):
    """Сверки подтверждённых подсчётов с поголовьем групп по учёту."""

    serializer_class = HeadcountReconciliationSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return HeadcountReconciliation.objects.none()
        qs = HeadcountReconciliation.objects.filter(tenant=tenant).select_related("target_group")
        state = self.request.query_params.get("status")
        if state:
            qs = qs.filter(status=state)
        group = self.request.query_params.get("group")
        if group:
            qs = qs.filter(target_group_id=group)
        session = self.request.query_params.get("session")
        if session:
            qs = qs.filter(session_id=session)
        return qs.prefetch_related("transfer_events", "culling_events").order_by("-created_at")

    @action(detail=True, methods=["post"], url_path="resolve")
    def resolve(self, request, pk=None):
        """Разобрать расхождение: связать события учёта или отметить ошибку подсчёта."""
        recon = self.get_object()
        if not user_has_permission(request.user, "transfer:write"):
            return Response({"detail": gettext("Нужно право на изменение учёта перемещений.")},
                            status=status.HTTP_403_FORBIDDEN)
        ser = ResolveReconciliationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        resolved, error = _review_call(
            services.resolve_reconciliation,
            reconciliation=recon, user=request.user,
            resolution=ser.validated_data["resolution"], note=ser.validated_data["note"],
            transfer_ids=ser.validated_data["transfer_ids"], culling_ids=ser.validated_data["culling_ids"],
        )
        if error is not None:
            return error
        return Response(HeadcountReconciliationSerializer(resolved).data)


class HealthAssessmentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = HealthAssessmentSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return HealthAssessment.objects.none()
        qs = HealthAssessment.objects.filter(tenant=tenant).select_related(
            "species", "animal", "source_capture", "source_point_cloud", "session", "model_version",
        )
        animal_id = self.request.query_params.get("animal")
        if animal_id:
            qs = qs.filter(animal_id=animal_id)
        species_id = self.request.query_params.get("species")
        if species_id:
            qs = qs.filter(species_id=species_id)
        only_effective = self.request.query_params.get("effective", "1").lower() not in {"0", "false", "no"}
        if only_effective:
            qs = qs.filter(is_effective=True)
        return qs.order_by("-assessed_at")

    @action(detail=False, methods=["post"], url_path="score")
    def score(self, request):
        ser = ScoreHealthSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tenant = _tenant(request)
        from apps.cameras.models import Capture
        from apps.core.models import Animal, Species

        capture = get_object_or_404(Capture, pk=ser.validated_data["capture_id"], tenant=tenant)
        species = get_object_or_404(Species, pk=ser.validated_data["species_id"])
        animal = None
        animal_id = ser.validated_data.get("animal_id")
        if animal_id:
            animal = get_object_or_404(Animal, pk=animal_id, tenant=tenant)
        model_version = None
        mv_id = ser.validated_data.get("model_version_id")
        if mv_id:
            model_version = get_object_or_404(ModelVersion.objects.visible_to(_tenant(request)), pk=mv_id)
        assessment = services.score_health_from_capture(
            tenant=tenant,
            species=species,
            capture=capture,
            animal=animal,
            unknown_animal_ref=ser.validated_data.get("unknown_animal_ref", ""),
            model_version=model_version,
            reviewer=request.user,
        )
        return Response(HealthAssessmentSerializer(assessment).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="override")
    def override(self, request, pk=None):
        parent = self.get_object()
        ser = OverrideHealthSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        override = services.override_health_assessment(
            parent=parent,
            new_score=ser.validated_data["score"],
            new_explanation=ser.validated_data["explanation"],
            reviewer=request.user,
            reviewer_comment=ser.validated_data.get("reviewer_comment", ""),
        )
        return Response(
            HealthAssessmentSerializer(override).data,
            status=status.HTTP_201_CREATED,
        )


# ---------------------------------------------------------------------------
# UploadedVideo
# ---------------------------------------------------------------------------
class UploadedVideoViewSet(viewsets.ModelViewSet):
    """
    Загрузка / запуск / просмотр обработанных видеофайлов.

    POST   /api/uploaded-videos/                — multipart upload
    GET    /api/uploaded-videos/                — список (tenant-scoped)
    GET    /api/uploaded-videos/{id}/           — детали + result
    POST   /api/uploaded-videos/{id}/start/     — запустить обработку
    POST   /api/uploaded-videos/{id}/cancel/    — отменить
    GET    /api/uploaded-videos/{id}/progress/  — JSON-прогресс (poll)
    GET    /api/uploaded-videos/{id}/events/    — связанные события подсчёта
    DELETE /api/uploaded-videos/{id}/           — удалить (только для admin)
    """

    serializer_class = UploadedVideoSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]
    # multipart — загрузка файла, JSON — start/cancel/from-demo со страницы
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return UploadedVideo.objects.none()
        return UploadedVideo.objects.filter(tenant=tenant).select_related(
            "model_version", "species", "uploaded_by", "counting_session",
        ).order_by("-created_at")

    def get_throttles(self):
        # Per-action throttle scope.
        if self.action == "create":
            self.throttle_scope = "cv_video_upload"
        elif self.action in ("start", "cancel"):
            self.throttle_scope = "cv_video_process"
        else:
            self.throttle_scope = "user"
        return super().get_throttles()

    def create(self, request, *args, **kwargs):
        from . import video_processing as vp

        tenant = _tenant(request)
        if tenant is None:
            return Response({"detail": gettext("Нет привязки к хозяйству.")}, status=403)

        ser = UploadedVideoCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        upload_file = ser.validated_data["file"]

        # Размер можно проверить заранее (без чтения файла).
        max_mb = int(getattr(settings, "CV_VIDEO_MAX_SIZE_MB", 2048))
        if upload_file.size > max_mb * 1024 * 1024:
            return Response(
                {"file": [gettext('Файл больше {max_mb} МБ — отклонено.').format(max_mb=max_mb)]},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        # Создаём запись и сохраняем файл.
        species = None
        if ser.validated_data.get("species_id"):
            from apps.core.models import Species
            species = get_object_or_404(Species, pk=ser.validated_data["species_id"])
        model_version = None
        if ser.validated_data.get("model_version_id"):
            model_version = get_object_or_404(ModelVersion.objects.visible_to(_tenant(request)), pk=ser.validated_data["model_version_id"])
        target_group = None
        if ser.validated_data.get("target_group_id"):
            from apps.core.models import HousingGroup
            target_group = get_object_or_404(HousingGroup, pk=ser.validated_data["target_group_id"], tenant=tenant)

        uv = UploadedVideo.objects.create(
            tenant=tenant,
            uploaded_by=request.user,
            file=upload_file,
            original_name=getattr(upload_file, "name", "")[:255],
            size_bytes=getattr(upload_file, "size", 0),
            mode=ser.validated_data.get("mode") or UploadedVideo.Mode.FAST,
            frame_skip=int(ser.validated_data.get("frame_skip", 3)),
            zone_config=ser.validated_data.get("zone_config") or {},
            direction=ser.validated_data.get("direction") or CountingSession.Direction.INTO_PEN,
            species=species,
            model_version=model_version,
            target_group=target_group,
            purpose=ser.validated_data.get("purpose") or CountingSession.Purpose.FULL_RECOUNT,
            expected_count=ser.validated_data.get("expected_count"),
            recorded_at=ser.validated_data.get("recorded_at"),
            status=UploadedVideo.Status.PENDING,
        )

        # Magic-bytes валидация — после сохранения файла на диск.
        try:
            mime, sha = vp.validate_video_file(
                path=uv.file.path,
                declared_name=uv.original_name,
                size_bytes=uv.size_bytes,
            )
            uv.mime_type = mime
            uv.sha256 = sha
            uv.save(update_fields=["mime_type", "sha256", "updated_at"])
        except ValueError as exc:
            # Удаляем загруженный файл с диска и саму запись.
            with contextlib.suppress(Exception):
                uv.file.delete(save=False)
            uv.delete()
            return Response({"file": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)

        return Response(UploadedVideoSerializer(uv).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="start")
    def start(self, request, pk=None):
        uv = self.get_object()
        if uv.status not in (UploadedVideo.Status.PENDING, UploadedVideo.Status.FAILED):
            return Response(
                {"detail": gettext('Нельзя запустить из статуса {status}.').format(status=uv.status)},
                status=status.HTTP_409_CONFLICT,
            )
        ser = StartUploadedVideoSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        from .tasks import process_uploaded_video_task
        try:
            res = process_uploaded_video_task.delay(
                str(uv.id),
                render_overlay=bool(ser.validated_data.get("render_overlay", False)),
            )
            uv.celery_task_id = res.id
            uv.status = UploadedVideo.Status.PENDING  # таск переключит на extracting
            uv.save(update_fields=["celery_task_id", "status", "updated_at"])
        except Exception as exc:
            logger.exception("Не удалось поставить задачу обработки в очередь")
            return Response({"detail": gettext('Ошибка очереди задач: {exc}').format(exc=exc)}, status=503)
        return Response(UploadedVideoSerializer(uv).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        uv = self.get_object()
        if uv.is_terminal:
            return Response(
                {"detail": gettext("Уже в терминальном статусе.")},
                status=status.HTTP_409_CONFLICT,
            )
        uv.status = UploadedVideo.Status.CANCELLED
        uv.finished_at = dj_tz.now()
        uv.save(update_fields=["status", "finished_at", "updated_at"])
        return Response(UploadedVideoSerializer(uv).data)

    @action(detail=True, methods=["get"], url_path="progress")
    def progress(self, request, pk=None):
        uv = self.get_object()
        from . import video_processing as vp
        prog = vp.read_progress(uv.id) or {}
        # Live-preview URL: всегда строим, чтобы UI мог `<img>` поллить даже
        # до первого вызова report_progress.
        live_preview_rel = vp.live_preview_url_relative(uv.id)
        try:
            from django.conf import settings as dj_settings
            media_url = (dj_settings.MEDIA_URL or "/media/").rstrip("/")
            live_preview_url = f"{media_url}/{live_preview_rel}"
        except Exception:
            live_preview_url = ""
        return Response({
            "id": str(uv.id),
            "status": uv.status,
            "progress_pct": uv.progress_pct,
            "result": uv.result_json,
            "live": prog,
            "live_preview_url": live_preview_url,
            # Прокинутые из live progress для удобства фронта (плоско):
            "count_in": prog.get("count_in"),
            "count_out": prog.get("count_out"),
            "inside": prog.get("inside"),
            "frame": prog.get("frame"),
            "events": prog.get("events"),
            "recent_events": prog.get("recent_events", []),
        })

    @action(detail=False, methods=["post"], url_path="from-demo")
    def from_demo(self, request):
        """
        Создать UploadedVideo из готового demo-файла на диске.

        POST body: {"demo_id": "pexels_854929" | "synth_gate_entry"}

        Безопасно: путь резолвится из `data/demo_videos/demo_dataset_manifest.json`
        или из заранее известного списка `media/cv_demo/synth_*.mp4`. Никакого
        user-controlled path traversal.
        """
        import json as _json
        from pathlib import Path

        from django.conf import settings as dj_settings
        from django.core.files.base import File

        from .models import CountingSession

        tenant = _tenant(request)
        if tenant is None:
            return Response({"detail": gettext("Нет привязки к хозяйству.")}, status=403)

        demo_id = (request.data.get("demo_id") or "").strip()
        if not demo_id or not all(c.isalnum() or c in "_-" for c in demo_id):
            return Response({"demo_id": [gettext("Некорректный идентификатор.")]}, status=400)

        base_dir = Path(getattr(dj_settings, "BASE_DIR", "."))
        manifest_path = base_dir / "data" / "demo_videos" / "demo_dataset_manifest.json"
        media_root = Path(getattr(dj_settings, "MEDIA_ROOT", "media"))

        # 1. ищем в реальном датасете
        chosen_file: Path | None = None
        chosen_meta: dict = {}
        if manifest_path.exists():
            try:
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = _json.load(f)
                for item in manifest.get("real_videos", []):
                    if item.get("id") == demo_id:
                        candidate = base_dir / "data" / "demo_videos" / item["relative_path"]
                        if candidate.exists():
                            chosen_file = candidate
                            chosen_meta = item
                        break
            except Exception as exc:
                logger.warning("Не удалось прочитать manifest: %s", exc)

        # 2. fallback — синтетические видео в media/cv_demo/
        if chosen_file is None and demo_id.startswith("synth_"):
            candidate = media_root / "cv_demo" / f"{demo_id}.mp4"
            if candidate.exists():
                chosen_file = candidate
                chosen_meta = {
                    "id": demo_id,
                    "scenario": demo_id.replace("synth_", ""),
                    "animal_type": "sheep",
                    "recommended_zones": {"line": [[480, 490], [480, 50]]},
                    "recommended_mode": "fast",
                }

        if chosen_file is None or not chosen_file.exists():
            return Response(
                {
                    "detail": (
                        gettext("Демо-видео «{demo_id}» не найдено на диске. Запустите `python scripts/download_demo_videos.py` или `python scripts/generate_sample_video.py --scenario ...`.").format(demo_id=demo_id)
                    )
                },
                status=404,
            )

        # Подготовим параметры обработки
        zone = chosen_meta.get("recommended_zones") or {}
        mode_val = chosen_meta.get("recommended_mode") or UploadedVideo.Mode.FAST
        if mode_val not in [c[0] for c in UploadedVideo.Mode.choices]:
            mode_val = UploadedVideo.Mode.FAST

        uv = UploadedVideo(
            tenant=tenant,
            uploaded_by=request.user,
            original_name=chosen_file.name,
            size_bytes=chosen_file.stat().st_size,
            mode=mode_val,
            frame_skip=3,
            zone_config=zone,
            direction=CountingSession.Direction.INTO_PEN,
            status=UploadedVideo.Status.PENDING,
        )
        try:
            with open(chosen_file, "rb") as f:
                uv.file.save(chosen_file.name, File(f), save=False)
            uv.save()
        except Exception as exc:
            logger.exception("from-demo save failed")
            return Response({"detail": gettext('Не удалось сохранить файл: {exc}').format(exc=exc)}, status=500)

        # Magic-bytes + SHA-256.
        try:
            from . import video_processing as vp
            mime, sha = vp.validate_video_file(
                path=uv.file.path,
                declared_name=uv.original_name,
                size_bytes=uv.size_bytes,
            )
            uv.mime_type = mime
            uv.sha256 = sha
            uv.save(update_fields=["mime_type", "sha256", "updated_at"])
        except Exception as exc:
            logger.warning("from-demo validate_video_file: %s", exc)
            # Не валим — файл уже в БД, пользователь может всё равно запустить.

        return Response(UploadedVideoSerializer(uv).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="latest-frame")
    def latest_frame(self, request, pk=None):
        """
        Отдать live JPEG-кадр (annotated overlay). 200 если файл есть, 404 если нет.
        Используется UI как `<img src=".../latest-frame/?t=...">` с no-cache.

        Защита от взаимоблокировки с writer'ом — writer пишет атомарно через
        os.replace, поэтому read всегда получает либо старый, либо новый,
        но не «полу-готовый».
        """
        from pathlib import Path

        from django.conf import settings as dj_settings
        from django.http import FileResponse, HttpResponse

        uv = self.get_object()
        media_root = getattr(dj_settings, "MEDIA_ROOT", "media")
        path = Path(str(media_root)) / "cv_live" / str(uv.id) / "latest.jpg"
        if not path.exists():
            return HttpResponse(status=404)
        try:
            f = open(path, "rb")
        except Exception:
            return HttpResponse(status=503)
        resp = FileResponse(f, content_type="image/jpeg")
        resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp["Pragma"] = "no-cache"
        resp["Expires"] = "0"
        return resp

    @action(detail=True, methods=["get"], url_path="events")
    def events(self, request, pk=None):
        uv = self.get_object()
        if uv.counting_session is None:
            return Response([])
        qs = uv.counting_session.events.order_by("occurred_at")
        return Response(CountingEventSerializer(qs, many=True).data)

    def perform_destroy(self, instance):
        """
        Удалить запись + файлы. Доступно только admin (CvAdminPermission проверим
        вручную, чтобы не плодить классы).
        """
        if getattr(self.request.user, "role", "") not in {"admin", "temp_admin"}:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied(gettext("Удалять видео может только администратор."))
        with contextlib.suppress(Exception):
            if instance.file:
                instance.file.delete(save=False)
        instance.delete()


class DifficultFrameViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = DifficultFrameSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CvAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return DifficultFrame.objects.none()
        qs = DifficultFrame.objects.filter(tenant=tenant).select_related(
            "uploaded_video", "counting_session", "model_version", "reviewed_by",
        ).order_by("-created_at")
        # фильтры
        reason = self.request.query_params.get("reason")
        if reason:
            qs = qs.filter(reason=reason)
        is_reviewed = self.request.query_params.get("reviewed")
        if is_reviewed in ("0", "false"):
            qs = qs.filter(is_reviewed=False)
        elif is_reviewed in ("1", "true"):
            qs = qs.filter(is_reviewed=True)
        return qs

    @action(detail=True, methods=["post"], url_path="mark-reviewed")
    def mark_reviewed(self, request, pk=None):
        df = self.get_object()
        ser = MarkReviewedSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        df.is_reviewed = True
        df.reviewed_by = request.user
        df.reviewed_at = dj_tz.now()
        if ser.validated_data.get("notes"):
            df.notes = (df.notes + "\n" if df.notes else "") + ser.validated_data["notes"]
        df.save(update_fields=["is_reviewed", "reviewed_by", "reviewed_at", "notes"])
        return Response(DifficultFrameSerializer(df).data)
