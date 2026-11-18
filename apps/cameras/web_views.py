"""
Web UI views для apps.cameras.

Использует Django session auth (через apps.accounts.middleware.TenantMiddleware).
Для AJAX-операций UI обращается к /api/cameras/* эндпоинтам с CSRF-токеном.
"""
from __future__ import annotations

import logging
import os

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views import View

from apps.accounts.decorators import RbacViewMixin
from apps.core.models import Location, Species

from . import storage as storage_layer
from .models import (
    CameraDevice,
    CameraSession,
    Capture,
    MultiCameraSession,
    PointCloud,
    RecordingSession,
)

logger = logging.getLogger(__name__)


# Имя дефолтной demo-камеры. Серийник — фиксированный, чтобы повторный клик
# «Создать demo-камеру» не плодил дубли.
DEMO_CAMERA_NAME = gettext_lazy("Демо-камера (видеофайл)")
DEMO_CAMERA_SERIAL = "demo-video-file-001"
DEMO_CAMERA_FILE_REL = "cv_demo/sample.mp4"


def _resolve_demo_video_path() -> str | None:
    """
    Найти готовый sample.mp4 или хотя бы каталог с PNG-fallback.
    Возвращает относительный (от MEDIA_ROOT) путь или None.
    """
    media_root = getattr(settings, "MEDIA_ROOT", None)
    if not media_root:
        return None
    candidates = [
        DEMO_CAMERA_FILE_REL,
        "cv_demo/sample.avi",
        "cv_demo/sample.mov",
    ]
    for rel in candidates:
        if os.path.exists(os.path.join(str(media_root), rel)):
            return rel
    return None


def _user_tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


def _check_tenant_or_403(request, obj):
    tenant = _user_tenant(request)
    if not tenant:
        return HttpResponseForbidden(gettext("Хозяйство не определено."))
    if obj.tenant_id != tenant.id:
        return HttpResponseForbidden(gettext("Доступ запрещён."))
    return None


class _PageAccess(RbacViewMixin):
    read_permission = "camera:read"
    write_permission = "camera:write"


class CameraListView(_PageAccess, View):
    """Список камер хозяйства + discovery."""

    template_name = "cameras/list.html"

    def get(self, request):
        tenant = _user_tenant(request)
        cameras = CameraDevice.objects.filter(tenant=tenant).order_by("name") if tenant else []
        demo_video_rel = _resolve_demo_video_path()
        return render(request, self.template_name, {
            "cameras": cameras,
            "kind_choices": CameraDevice.Kind.choices,
            "demo_video_available": bool(demo_video_rel),
            "demo_video_path": demo_video_rel or "",
        })


class EnsureDemoCameraView(_PageAccess, View):
    """
    POST: гарантирует существование демонстрационной камеры (kind=video_file)
    в текущем tenant. Если уже есть — возвращает её. Если нет — создаёт.

    Назначение: одна кнопка для подготовки демо за 5 секунд.
    Безопасно: идемпотентно (get_or_create по serial_number).
    """

    def post(self, request):
        tenant = _user_tenant(request)
        if tenant is None:
            return HttpResponseForbidden(gettext("Нет привязки к хозяйству."))
        demo_rel = _resolve_demo_video_path()
        if not demo_rel:
            messages.error(
                request,
                gettext("Файл демо-видео не найден. Сгенерируйте его командой "
                "`python scripts/generate_sample_video.py` (в контейнере web: "
                "`docker compose exec web python scripts/generate_sample_video.py`)."),
            )
            return redirect("cameras:list")
        cam, created = CameraDevice.objects.get_or_create(
            tenant=tenant,
            serial_number=DEMO_CAMERA_SERIAL,
            defaults={
                "name": DEMO_CAMERA_NAME,
                "kind": CameraDevice.Kind.VIDEO_FILE,
                "supports_rgb": True,
                "supports_depth": False,
                "supports_point_cloud": False,
                "supports_imu": False,
                "status": CameraDevice.Status.ONLINE,
                "is_active": True,
                "config_json": {
                    "file_path": demo_rel,
                    "loop": True,
                    "target_fps": 12,
                    "resolution": [640, 360],
                    "read_timeout_s": 3.0,
                },
                "default_resolution": "640x360",
                "default_fps": 12,
            },
        )
        # Гарантия что путь и параметры синхронизированы (если файл переехал).
        if not created:
            updated = False
            cfg = dict(cam.config_json or {})
            if cfg.get("file_path") != demo_rel:
                cfg["file_path"] = demo_rel
                updated = True
            cfg.setdefault("loop", True)
            cfg.setdefault("target_fps", 12)
            cfg.setdefault("resolution", [640, 360])
            cfg.setdefault("read_timeout_s", 3.0)
            if cam.kind != CameraDevice.Kind.VIDEO_FILE:
                cam.kind = CameraDevice.Kind.VIDEO_FILE
                updated = True
            if cam.status not in (CameraDevice.Status.ONLINE, CameraDevice.Status.BUSY):
                cam.status = CameraDevice.Status.ONLINE
                updated = True
            cam.config_json = cfg
            if updated:
                cam.save(update_fields=["kind", "status", "config_json", "updated_at"])
        action = gettext("создана") if created else gettext("обновлена")
        messages.success(
            request,
            gettext('Демо-камера «{name}» {action}. Нажмите «Открыть поток», чтобы увидеть изображение.').format(name=cam.name, action=action),
        )
        return redirect("cameras:list")


class CaptureView(_PageAccess, View):
    """Главная страница съёмки: выбор камеры, preview, кнопки."""

    template_name = "cameras/capture.html"

    def get(self, request):
        tenant = _user_tenant(request)
        cameras = (
            CameraDevice.objects.filter(tenant=tenant, is_active=True).order_by("name")
            if tenant else []
        )
        species_list = Species.objects.all().order_by("name")
        sessions = (
            CameraSession.objects.filter(tenant=tenant).order_by("-created_at")[:10]
            if tenant else []
        )
        return render(request, self.template_name, {
            "cameras": cameras,
            "species_list": species_list,
            "recent_sessions": sessions,
        })


class SessionDetailView(_PageAccess, View):
    template_name = "cameras/session_detail.html"

    def get(self, request, session_id):
        try:
            session = CameraSession.objects.select_related(
                "camera", "species", "animal", "operator",
            ).get(pk=session_id)
        except CameraSession.DoesNotExist as exc:
            raise Http404 from exc
        deny = _check_tenant_or_403(request, session)
        if deny:
            return deny

        captures = session.captures.order_by("captured_at")
        clouds = session.point_clouds.order_by("captured_at")
        return render(request, self.template_name, {
            "session": session,
            "captures": captures,
            "clouds": clouds,
        })


class PointCloudListView(_PageAccess, View):
    template_name = "cameras/point_clouds.html"

    def get(self, request):
        tenant = _user_tenant(request)
        if not tenant:
            clouds = PointCloud.objects.none()
        else:
            clouds = PointCloud.objects.filter(tenant=tenant).select_related(
                "session", "camera", "animal", "parent_cloud",
            ).order_by("-captured_at")[:200]
        return render(request, self.template_name, {"clouds": clouds})


class MultiCameraView(_PageAccess, View):
    """Страница multi-camera записи."""

    template_name = "cameras/multi.html"

    def get(self, request):
        tenant = _user_tenant(request)
        if not tenant:
            return render(request, self.template_name, {
                "cameras": [], "species_list": [], "locations": [], "recent_multi": [],
            })
        cameras = CameraDevice.objects.filter(tenant=tenant, is_active=True).order_by("name")
        species_list = Species.objects.all().order_by("name")
        locations = Location.objects.filter(tenant=tenant).order_by("name")
        recent_multi = MultiCameraSession.objects.filter(tenant=tenant).order_by("-created_at")[:20]
        return render(request, self.template_name, {
            "cameras": cameras,
            "species_list": species_list,
            "locations": locations,
            "recent_multi": recent_multi,
        })


class RecordingsListView(_PageAccess, View):
    """История записи (recordings)."""

    template_name = "cameras/recordings.html"

    def get(self, request):
        tenant = _user_tenant(request)
        cameras = []
        if tenant:
            cameras = CameraDevice.objects.filter(tenant=tenant).order_by("name")
        return render(request, self.template_name, {"cameras": cameras})


class RecordingDetailView(_PageAccess, View):
    """Детали одной записи (страница с manifest + MJPEG/проигрывателем)."""

    template_name = "cameras/recording_detail.html"

    def _recording(self, request, recording_id):
        try:
            return RecordingSession.objects.select_related(
                "camera", "camera_session", "multi_session",
            ).get(pk=recording_id)
        except RecordingSession.DoesNotExist as exc:
            raise Http404 from exc

    def get(self, request, recording_id):
        rec = self._recording(request, recording_id)
        deny = _check_tenant_or_403(request, rec)
        if deny:
            return deny
        manifest = storage_layer.read_recording_manifest(rec.storage_prefix) or {}
        return render(request, self.template_name, {
            "recording": rec,
            "manifest": manifest,
            "upload_pending": bool((rec.metadata_json or {}).get("upload_pending")),
        })

    def post(self, request, recording_id):
        """Повторить выгрузку файлов записи в хранилище."""
        from .recording_services import retry_recording_upload

        rec = self._recording(request, recording_id)
        deny = _check_tenant_or_403(request, rec)
        if deny:
            return deny
        rec = retry_recording_upload(rec)
        if (rec.metadata_json or {}).get("upload_pending"):
            messages.error(request, gettext("Выгрузка снова не удалась. Локальные файлы сохранены."))
        else:
            messages.success(request, gettext("Файлы записи выгружены в хранилище."))
        return redirect("cameras:recording_detail", recording_id=rec.id)


class ModelRegistryView(_PageAccess, View):
    """Просмотр реестра моделей (apps.cv.ModelVersion) + manifest скачиваемых."""

    template_name = "cameras/models.html"

    def get(self, request):
        import json
        from pathlib import Path

        from django.conf import settings as django_settings

        from apps.cv.models import ModelVersion

        db_models = ModelVersion.objects.visible_to(_user_tenant(request)).order_by("task", "name", "-created_at")[:200]
        manifest = None
        manifest_path = Path(django_settings.BASE_DIR) / "models" / "manifest.json"
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                manifest = None
        return render(request, self.template_name, {
            "db_models": db_models,
            "manifest": manifest,
        })


class CaptureFileView(_PageAccess, View):
    """Защищённая раздача файлов снимков (tenant-isolation)."""

    def get(self, request, capture_id):
        try:
            capture = Capture.objects.get(pk=capture_id)
        except Capture.DoesNotExist as exc:
            raise Http404 from exc
        deny = _check_tenant_or_403(request, capture)
        if deny:
            return deny
        try:
            data = storage_layer.read_bytes(capture.file_path)
        except FileNotFoundError as exc:
            raise Http404 from exc
        from io import BytesIO

        resp = FileResponse(BytesIO(data), filename=capture.file_path.rsplit("/", 1)[-1])
        if capture.mime_type:
            resp["Content-Type"] = capture.mime_type
        return resp


class PointCloudFileView(_PageAccess, View):
    def get(self, request, cloud_id):
        try:
            cloud = PointCloud.objects.get(pk=cloud_id)
        except PointCloud.DoesNotExist as exc:
            raise Http404 from exc
        deny = _check_tenant_or_403(request, cloud)
        if deny:
            return deny
        try:
            data = storage_layer.read_bytes(cloud.file_path)
        except FileNotFoundError as exc:
            raise Http404 from exc
        from io import BytesIO

        resp = FileResponse(BytesIO(data), filename=cloud.file_path.rsplit("/", 1)[-1])
        ext = cloud.file_format
        resp["Content-Type"] = {
            "ply": "application/octet-stream",
            "pcd": "application/octet-stream",
            "npy": "application/octet-stream",
            "xyz": "text/plain",
            "obj": "model/obj",
        }.get(ext, "application/octet-stream")
        return resp
