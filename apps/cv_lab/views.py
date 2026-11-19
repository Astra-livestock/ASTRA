"""API-вьюхи apps.cv_lab — admin-only."""
from __future__ import annotations

import contextlib
import logging
import tempfile
from pathlib import Path

from django.conf import settings
from django.utils import timezone as dj_tz
from django.utils.decorators import method_decorator
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.cache import never_cache
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import TenantPermission
from apps.cv.models import ModelVersion

from .models import (
    LabAnnotation,
    LabCountingGT,
    LabDataset,
    LabDatasetItem,
    LabLiveSession,
    LabLiveTick,
    LabMetricSnapshot,
    LabPrediction,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
)
from .permissions import LabAdminPermission
from .serializers import (
    ExtractFramesSerializer,
    ImportDatasetSerializer,
    LabAnnotationSerializer,
    LabCountingGTSerializer,
    LabDatasetItemSerializer,
    LabDatasetSerializer,
    LabLiveSessionSerializer,
    LabLiveTickSerializer,
    LabMetricSnapshotSerializer,
    LabPredictionSerializer,
    LabRunSerializer,
    LabSessionSerializer,
    LabTrainingJobSerializer,
    LabTrainingMetricSerializer,
)
from .services.audit import record_audit
from .services.runner import read_run_progress
from .services.system_info import get_system_snapshot
from .tasks import (
    execute_lab_run_task,
    generate_lab_pdf_task,
    lab_extract_frames_task,
    lab_import_dataset_task,
    promote_difficult_frames_task,
    read_dataset_progress,
    run_live_session_task,
    train_lab_model_task,
)

logger = logging.getLogger(__name__)


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


def _safe_uuid_filter(qs, field_name, value):
    """Безопасно отфильтровать queryset по UUID-полю.

    При невалидном UUID Django.filter() бросает ValidationError → 500.
    Этот хелпер ловит её и возвращает пустой queryset (что эквивалентно
    «такого id нет в нашей БД»).
    """
    if not value:
        return qs
    try:
        import uuid as _uuid

        _uuid.UUID(str(value))
    except (ValueError, TypeError):
        return qs.none()
    return qs.filter(**{field_name: value})


class LabSessionViewSet(viewsets.ModelViewSet):
    """CRUD сессий лаборатории. Только admin/temp_admin, scope по tenant."""

    serializer_class = LabSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabSession.objects.none()
        qs = LabSession.objects.filter(tenant=tenant).select_related(
            "default_model_version", "created_by"
        )
        kind = self.request.query_params.get("kind")
        status_q = self.request.query_params.get("status")
        if kind:
            qs = qs.filter(kind=kind)
        if status_q:
            qs = qs.filter(status=status_q)
        return qs.order_by("-created_at")

    def perform_create(self, serializer):
        tenant = _tenant(self.request)
        obj = serializer.save(tenant=tenant, created_by=self.request.user)
        record_audit(
            lab_session=obj,
            user=self.request.user,
            action="lab_session.create",
            payload={"kind": obj.kind, "name": obj.name},
        )

    def perform_update(self, serializer):
        obj = serializer.save()
        record_audit(
            lab_session=obj,
            user=self.request.user,
            action="lab_session.update",
            payload={"status": obj.status},
        )

    def perform_destroy(self, instance):
        record_audit(
            lab_session=None,
            user=self.request.user,
            action="lab_session.delete",
            payload={"id": str(instance.id), "name": instance.name},
        )
        instance.delete()

    @action(detail=True, methods=["post"], url_path="archive")
    def archive(self, request, pk=None):
        obj = self.get_object()
        obj.status = LabSession.Status.ARCHIVED
        obj.save(update_fields=["status", "updated_at"])
        record_audit(
            lab_session=obj, user=request.user, action="lab_session.archive", payload={}
        )
        return Response(LabSessionSerializer(obj).data)


class LabDatasetViewSet(viewsets.ModelViewSet):
    """CRUD датасетов. Tenant scope через lab_session.tenant."""

    serializer_class = LabDatasetSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabDataset.objects.none()
        qs = LabDataset.objects.filter(lab_session__tenant=tenant).select_related(
            "lab_session", "created_by"
        )
        qs = _safe_uuid_filter(qs, "lab_session_id", self.request.query_params.get("lab_session"))
        return qs.order_by("-created_at")

    def perform_create(self, serializer):
        # tenant проверяется через FK lab_session — DRF откинет если lab_session чужой
        # (он не в нашем queryset). Дополнительная проверка ниже.
        lab_session: LabSession = serializer.validated_data["lab_session"]
        tenant = _tenant(self.request)
        if lab_session.tenant_id != getattr(tenant, "id", None):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Сессия лаборатории принадлежит другому хозяйству."))
        obj = serializer.save(created_by=self.request.user)
        record_audit(
            lab_session=lab_session,
            user=self.request.user,
            action="lab_dataset.create",
            payload={"name": obj.name, "kind": obj.kind},
        )

    @action(detail=True, methods=["post"], url_path="extract-from-video")
    def extract_from_video(self, request, pk=None):
        """Запустить асинхронное извлечение кадров из cv.UploadedVideo."""
        dataset = self.get_object()
        ser = ExtractFramesSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        params = ser.validated_data

        # Проверим, что видео принадлежит тому же tenant.
        from apps.cv.models import UploadedVideo

        try:
            video = UploadedVideo.objects.get(
                pk=params["uploaded_video_id"], tenant=dataset.lab_session.tenant
            )
        except UploadedVideo.DoesNotExist:
            return Response({"detail": gettext("Видео не найдено.")}, status=404)

        task = lab_extract_frames_task.delay(
            str(dataset.id),
            str(video.id),
            params["every_n_frames"],
            params["max_frames"],
        )
        record_audit(
            lab_session=dataset.lab_session,
            user=request.user,
            action="lab_dataset.extract_frames",
            payload={
                "dataset_id": str(dataset.id),
                "uploaded_video_id": str(video.id),
                "every_n_frames": params["every_n_frames"],
                "max_frames": params["max_frames"],
                "task_id": task.id,
            },
        )
        return Response({"task_id": task.id, "dataset_id": str(dataset.id)})

    @action(
        detail=True,
        methods=["post"],
        url_path="import",
        parser_classes=[MultiPartParser, FormParser],
    )
    def import_dataset(self, request, pk=None):
        """Загрузить файл COCO/YOLO/VOC/CSV и запустить асинхронный импорт."""
        dataset = self.get_object()
        ser = ImportDatasetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        kind = ser.validated_data["kind"]
        upload = ser.validated_data["file"]
        # Тот же предел, что для видео и в nginx (CV_VIDEO_MAX_SIZE_MB)
        max_mb = int(settings.CV_VIDEO_MAX_SIZE_MB)
        if upload.size > max_mb * 1024 * 1024:
            return Response(
                {"file": [gettext("Файл больше {max_mb} МБ — отклонено.").format(max_mb=max_mb)]},
                status=413,
            )

        # Сохраняем файл во временное место, передаём путь в Celery.
        suffix = Path(upload.name).suffix or ".bin"
        tmp = tempfile.NamedTemporaryFile(prefix="cv_lab_import_", suffix=suffix, delete=False)
        try:
            for chunk in upload.chunks():
                tmp.write(chunk)
            tmp.flush()
            tmp.close()
            task = lab_import_dataset_task.delay(str(dataset.id), tmp.name, kind)
        except Exception:
            with contextlib.suppress(Exception):  # noqa: BLE001
                Path(tmp.name).unlink(missing_ok=True)
            raise

        # Также положим оригинал в source_file для аудита
        dataset.source_file.save(upload.name, upload, save=False)
        dataset.source_kind = {
            "coco": LabDataset.SourceKind.COCO_JSON,
            "yolo": LabDataset.SourceKind.YOLO_ZIP,
            "voc": LabDataset.SourceKind.PASCAL_VOC,
            "csv": LabDataset.SourceKind.CSV_COUNTS,
        }[kind]
        dataset.save(update_fields=["source_file", "source_kind", "updated_at"])

        record_audit(
            lab_session=dataset.lab_session,
            user=request.user,
            action="lab_dataset.import",
            payload={"kind": kind, "task_id": task.id, "filename": upload.name},
        )
        return Response({"task_id": task.id, "dataset_id": str(dataset.id)})

    @action(detail=True, methods=["get"], url_path="progress")
    def progress(self, request, pk=None):
        dataset = self.get_object()
        payload = read_dataset_progress(str(dataset.id)) or {}
        return Response(payload)

    @action(detail=True, methods=["post"], url_path="import-difficult")
    def import_difficult(self, request, pk=None):
        """Перенести DifficultFrame в LabDatasetItem (этап 6)."""
        dataset = self.get_object()
        reason = request.data.get("reason")
        limit = int(request.data.get("limit", 200))
        task = promote_difficult_frames_task.delay(str(dataset.id), reason, limit)
        record_audit(
            lab_session=dataset.lab_session,
            user=request.user,
            action="lab_dataset.import_difficult",
            payload={"reason": reason, "limit": limit, "task_id": task.id},
        )
        return Response({"task_id": task.id})


class LabDatasetItemViewSet(viewsets.ReadOnlyModelViewSet):
    """Чтение кадров датасета. Изменения — через LabAnnotationViewSet."""

    serializer_class = LabDatasetItemSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabDatasetItem.objects.none()
        qs = LabDatasetItem.objects.filter(
            dataset__lab_session__tenant=tenant
        ).select_related("dataset", "source_video", "capture")
        qs = _safe_uuid_filter(qs, "dataset_id", self.request.query_params.get("dataset"))
        return qs.order_by("dataset", "frame_index")


class LabAnnotationViewSet(viewsets.ModelViewSet):
    """CRUD bbox-разметки. Создаются операторами вручную в Konva-аннотаторе."""

    serializer_class = LabAnnotationSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabAnnotation.objects.none()
        qs = LabAnnotation.objects.filter(
            item__dataset__lab_session__tenant=tenant
        ).select_related("item", "item__dataset")
        qs = _safe_uuid_filter(qs, "item_id", self.request.query_params.get("item"))
        return qs.order_by("item", "id")

    def perform_create(self, serializer):
        item: LabDatasetItem = serializer.validated_data["item"]
        tenant = _tenant(self.request)
        if item.dataset.lab_session.tenant_id != getattr(tenant, "id", None):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Кадр датасета принадлежит другому хозяйству."))
        serializer.save(author=self.request.user, source=LabAnnotation.Source.MANUAL)
        # Lazy recount: достаточно увеличить счётчик у датасета без полного перебора.
        ds = item.dataset
        ds.num_annotations = LabAnnotation.objects.filter(item__dataset=ds).count()
        ds.save(update_fields=["num_annotations", "updated_at"])

    def perform_destroy(self, instance):
        ds = instance.item.dataset
        super().perform_destroy(instance)
        ds.num_annotations = LabAnnotation.objects.filter(item__dataset=ds).count()
        ds.save(update_fields=["num_annotations", "updated_at"])


class LabCountingGTViewSet(viewsets.ModelViewSet):
    serializer_class = LabCountingGTSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabCountingGT.objects.none()
        qs = LabCountingGT.objects.filter(dataset__lab_session__tenant=tenant)
        qs = _safe_uuid_filter(qs, "dataset_id", self.request.query_params.get("dataset"))
        return qs.order_by("-created_at")


class LabRunViewSet(viewsets.ModelViewSet):
    """CRUD прогонов модели. Start/cancel/progress/metrics — actions."""

    serializer_class = LabRunSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabRun.objects.none()
        qs = LabRun.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "dataset", "model_version", "uploaded_video")
        qs = _safe_uuid_filter(qs, "lab_session_id", self.request.query_params.get("lab_session"))
        return qs.order_by("-created_at")

    def perform_create(self, serializer):
        lab_session: LabSession = serializer.validated_data["lab_session"]
        tenant = _tenant(self.request)
        if lab_session.tenant_id != getattr(tenant, "id", None):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Сессия лаборатории принадлежит другому хозяйству."))
        obj = serializer.save()
        record_audit(
            lab_session=lab_session,
            user=self.request.user,
            action="lab_run.create",
            payload={"model_version_id": str(obj.model_version_id), "kind": obj.kind},
        )

    @action(detail=True, methods=["post"], url_path="start")
    def start(self, request, pk=None):
        run = self.get_object()
        if run.status in (LabRun.Status.RUNNING, LabRun.Status.COMPLETED):
            return Response({"detail": gettext('Прогон уже в статусе {status}.').format(status=run.status)}, status=400)
        task = execute_lab_run_task.delay(str(run.id))
        run.celery_task_id = task.id
        run.status = LabRun.Status.RUNNING
        run.progress_pct = 1
        run.save(update_fields=["celery_task_id", "status", "progress_pct", "updated_at"])
        record_audit(
            lab_session=run.lab_session,
            user=request.user,
            action="lab_run.start",
            payload={"run_id": str(run.id), "task_id": task.id},
        )
        return Response({"task_id": task.id, "run_id": str(run.id)})

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        run = self.get_object()
        if run.status not in (LabRun.Status.PENDING, LabRun.Status.RUNNING):
            return Response({"detail": gettext("Нельзя отменить — некорректный статус.")}, status=400)
        run.status = LabRun.Status.CANCELLED
        run.finished_at = dj_tz.now() if hasattr(dj_tz, "now") else None
        run.save(update_fields=["status", "finished_at", "updated_at"])
        record_audit(
            lab_session=run.lab_session,
            user=request.user,
            action="lab_run.cancel",
            payload={"run_id": str(run.id)},
        )
        return Response({"detail": "Cancelled"})

    @action(detail=True, methods=["get"], url_path="progress")
    def progress(self, request, pk=None):
        run = self.get_object()
        payload = read_run_progress(str(run.id)) or {}
        payload.setdefault("status", run.status)
        payload.setdefault("pct", run.progress_pct)
        return Response(payload)

    @action(detail=True, methods=["get"], url_path="metrics")
    def metrics(self, request, pk=None):
        run = self.get_object()
        snapshots = LabMetricSnapshot.objects.filter(run=run)
        return Response(
            {snap.kind: snap.data_json for snap in snapshots}
        )

    @action(detail=True, methods=["get"], url_path="predictions")
    def predictions(self, request, pk=None):
        run = self.get_object()
        qs = LabPrediction.objects.filter(run=run).order_by("frame_index", "-score")[:5000]
        ser = LabPredictionSerializer(qs, many=True)
        return Response(ser.data)

    @action(detail=True, methods=["post"], url_path="report-pdf")
    def report_pdf(self, request, pk=None):
        """POST /api/cv/lab/runs/{id}/report-pdf/ — запустить генерацию PDF (этап 6)."""
        run = self.get_object()
        task = generate_lab_pdf_task.delay(str(run.id))
        return Response({"task_id": task.id})

    def _selected_runs(self, request) -> list[LabRun]:
        """?runs=id1,id2,… в заданном порядке (первый — базовый); чужие и неизвестные id — 404."""
        import uuid

        from django.http import Http404

        raw = [x for x in (request.query_params.get("runs") or "").split(",") if x.strip()]
        try:
            ids = list(dict.fromkeys(uuid.UUID(x.strip()) for x in raw))
        except ValueError as exc:
            raise Http404 from exc
        found = {r.id: r for r in self.get_queryset().filter(id__in=ids)}
        if len(found) != len(ids):
            raise Http404
        return [found[i] for i in ids]

    @extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Сравнение прогонов на одном наборе (?runs=id1,id2)"))
    @action(detail=False, methods=["get"], url_path="compare")
    def compare(self, request):
        from .services.evidence import compare_runs

        try:
            return Response(compare_runs(self._selected_runs(request)))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)

    @extend_schema(responses={(200, "application/zip"): OpenApiTypes.BINARY},
                   summary=gettext_lazy("ZIP с материалами прогонов: манифест, метрики, подсчёт по кадрам"))
    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request):
        from django.http import HttpResponse

        from .services.evidence import build_evidence_zip

        runs = self._selected_runs(request)
        try:
            payload = build_evidence_zip(runs)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        record_audit(lab_session=runs[0].lab_session, user=request.user, action="lab_run.export",
                     payload={"runs": [str(r.id) for r in runs]})
        resp = HttpResponse(payload, content_type="application/zip")
        resp["Content-Disposition"] = f'attachment; filename="astra-evaluation-{dj_tz.now():%Y%m%d-%H%M}.zip"'
        return resp

    @action(detail=True, methods=["post"], url_path="evaluate-counting")
    def evaluate_counting_action(self, request, pk=None):
        """Запустить расчёт counting-метрик после изменения GT (этап 4)."""
        from .services.counting_runner import evaluate_counting_for_run

        run = self.get_object()
        result = evaluate_counting_for_run(run.id)
        record_audit(
            lab_session=run.lab_session,
            user=request.user,
            action="lab_run.evaluate_counting",
            payload={"run_id": str(run.id), "available": bool(result.get("available"))},
        )
        return Response(result)


class LabMetricSnapshotViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = LabMetricSnapshotSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabMetricSnapshot.objects.none()
        qs = LabMetricSnapshot.objects.filter(
            run__lab_session__tenant=tenant
        )
        qs = _safe_uuid_filter(qs, "run_id", self.request.query_params.get("run"))
        return qs.order_by("run", "kind")


class LabLiveSessionViewSet(viewsets.ModelViewSet):
    """CRUD live-сессий + start/stop actions."""

    serializer_class = LabLiveSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabLiveSession.objects.none()
        return LabLiveSession.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "camera", "model_version").order_by("-created_at")

    def perform_create(self, serializer):
        lab_session: LabSession = serializer.validated_data["lab_session"]
        tenant = _tenant(self.request)
        if lab_session.tenant_id != getattr(tenant, "id", None):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Сессия лаборатории принадлежит другому хозяйству."))
        obj = serializer.save()
        record_audit(
            lab_session=lab_session,
            user=self.request.user,
            action="lab_live_session.create",
            payload={"camera_id": str(obj.camera_id)},
        )

    @action(detail=True, methods=["post"], url_path="start")
    def start(self, request, pk=None):
        sess = self.get_object()
        if sess.status == LabLiveSession.Status.RUNNING:
            return Response({"detail": gettext("Уже идёт")}, status=400)
        task = run_live_session_task.delay(str(sess.id))
        sess.celery_task_id = task.id
        sess.save(update_fields=["celery_task_id"])
        return Response({"task_id": task.id})

    @action(detail=True, methods=["post"], url_path="stop")
    def stop(self, request, pk=None):
        sess = self.get_object()
        sess.status = LabLiveSession.Status.STOPPED
        sess.stopped_at = dj_tz.now()
        sess.save(update_fields=["status", "stopped_at"])
        return Response({"detail": "stopped"})

    @action(detail=True, methods=["get"], url_path="ticks")
    def ticks(self, request, pk=None):
        sess = self.get_object()
        qs = LabLiveTick.objects.filter(live_session=sess).order_by("-ts")[:200]
        ser = LabLiveTickSerializer(qs, many=True)
        return Response(ser.data)


class LabTrainingJobViewSet(viewsets.ModelViewSet):
    """CRUD + start/cancel/promote задач дообучения."""

    serializer_class = LabTrainingJobSerializer
    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return LabTrainingJob.objects.none()
        return LabTrainingJob.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "base_model_version", "output_model_version", "dataset").order_by("-created_at")

    def perform_create(self, serializer):
        lab_session: LabSession = serializer.validated_data["lab_session"]
        tenant = _tenant(self.request)
        if lab_session.tenant_id != getattr(tenant, "id", None):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Сессия лаборатории принадлежит другому хозяйству."))
        obj = serializer.save()
        record_audit(
            lab_session=lab_session,
            user=self.request.user,
            action="lab_training_job.create",
            payload={"base_model_id": str(obj.base_model_version_id), "dataset_id": str(obj.dataset_id)},
        )

    @action(detail=True, methods=["post"], url_path="start")
    def start(self, request, pk=None):
        job = self.get_object()
        if job.status == LabTrainingJob.Status.RUNNING:
            return Response({"detail": gettext("Уже идёт")}, status=400)
        task = train_lab_model_task.delay(str(job.id))
        job.celery_task_id = task.id
        job.status = LabTrainingJob.Status.RUNNING
        job.save(update_fields=["celery_task_id", "status", "updated_at"])
        return Response({"task_id": task.id})

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        job = self.get_object()
        job.status = LabTrainingJob.Status.CANCELLED
        job.finished_at = dj_tz.now()
        job.save(update_fields=["status", "finished_at", "updated_at"])
        return Response({"detail": "cancelled"})

    @action(detail=True, methods=["post"], url_path="promote")
    def promote(self, request, pk=None):
        """Изменить статус output ModelVersion с draft на validated/production."""
        job = self.get_object()
        if not job.output_model_version_id:
            return Response({"detail": gettext("Нет итоговой модели")}, status=400)
        new_status = request.data.get("status", "validated")
        allowed = {ModelVersion.Status.VALIDATED, ModelVersion.Status.PRODUCTION, ModelVersion.Status.DEPRECATED}
        if new_status not in allowed:
            return Response({"status": [gettext('Допустимо: {join}.').format(join=', '.join(sorted(allowed)))]}, status=400)
        mv = job.output_model_version
        mv.status = new_status
        mv.save(update_fields=["status", "updated_at"])
        record_audit(
            lab_session=job.lab_session,
            user=request.user,
            action="lab_training_job.promote",
            payload={"model_version_id": str(mv.id), "new_status": new_status},
        )
        return Response({"model_version_id": str(mv.id), "status": new_status})

    @action(detail=True, methods=["get"], url_path="metrics")
    def metrics(self, request, pk=None):
        job = self.get_object()
        qs = LabTrainingMetric.objects.filter(job=job).order_by("epoch")
        return Response(LabTrainingMetricSerializer(qs, many=True).data)


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Окружение лаборатории: CPU, GPU, библиотеки"))
@method_decorator(never_cache, name="dispatch")
class SystemSnapshotView(APIView):
    """GET /api/cv/lab/system/snapshot/ — текущий live-снимок окружения/CPU/GPU/библиотек.

    never_cache: запрещаем любой промежуточный HTTP-кэш (браузер/прокси), чтобы после
    смены окружения/ПК пользователь всегда видел актуальные данные, а не закешированный ответ.
    """

    permission_classes = [IsAuthenticated, TenantPermission, LabAdminPermission]

    def get(self, request):
        return Response(get_system_snapshot())
