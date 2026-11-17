from __future__ import annotations

import json

from django.conf import settings
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import render
from django.utils.translation import gettext
from django.views import View

from apps.accounts.decorators import RbacViewMixin
from apps.cameras.models import Capture
from apps.core.models import Species

from .models import (
    CountingSession,
    DifficultFrame,
    HealthAssessment,
    InferenceRun,
    ModelVersion,
    UploadedVideo,
)


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


class _PageAccess(RbacViewMixin):
    read_permission = "cv:read"
    write_permission = "cv:write"


class CountingListView(_PageAccess, View):
    template_name = "cv/counting.html"

    def get(self, request):
        tenant = _tenant(request)
        sessions = (
            CountingSession.objects.filter(tenant=tenant).select_related(
                "camera", "species", "location",
            ).order_by("-created_at")[:50] if tenant else []
        )
        from apps.cameras.models import CameraDevice

        cameras = (
            CameraDevice.objects.filter(tenant=tenant, is_active=True).order_by("name")
            if tenant else []
        )
        species_list = Species.objects.all().order_by("name")
        return render(request, self.template_name, {
            "sessions": sessions,
            "cameras": cameras,
            "species_list": species_list,
        })


class CountingDetailView(_PageAccess, View):
    template_name = "cv/counting_detail.html"

    def get(self, request, session_id):
        tenant = _tenant(request)
        try:
            session = CountingSession.objects.select_related(
                "camera", "species", "location", "model_version", "reviewer", "operator",
            ).get(pk=session_id)
        except CountingSession.DoesNotExist as exc:
            raise Http404 from exc
        if session.tenant_id != getattr(tenant, "id", None):
            return HttpResponseForbidden(gettext("Доступ запрещён."))
        events = session.events.order_by("occurred_at")
        corrections = session.corrections.order_by("-created_at")
        return render(request, self.template_name, {
            "session": session,
            "events": events,
            "corrections": corrections,
        })


class HealthListView(_PageAccess, View):
    template_name = "cv/health.html"

    def get(self, request):
        tenant = _tenant(request)
        if not tenant:
            return render(request, self.template_name, {
                "assessments": [], "captures": [], "species_list": [],
            })
        assessments = HealthAssessment.objects.filter(tenant=tenant).select_related(
            "species", "animal", "source_capture", "reviewer",
        ).order_by("-assessed_at")[:50]
        captures = Capture.objects.filter(
            tenant=tenant,
            kind=Capture.Kind.RGB,
        ).order_by("-captured_at")[:50]
        species_list = Species.objects.all().order_by("name")
        return render(request, self.template_name, {
            "assessments": assessments,
            "captures": captures,
            "species_list": species_list,
            "score_range": [1, 2, 3, 4, 5],
        })


class HistoryView(_PageAccess, View):
    template_name = "cv/history.html"

    def get(self, request):
        tenant = _tenant(request)
        if not tenant:
            return render(request, self.template_name, {"runs": []})
        runs = InferenceRun.objects.filter(tenant=tenant).select_related(
            "model_version",
        ).order_by("-created_at")[:200]
        return render(request, self.template_name, {"runs": runs})


# ---------------------------------------------------------------------------
# UploadedVideo screens
# ---------------------------------------------------------------------------
class VideoUploadListView(_PageAccess, View):
    template_name = "cv/video_upload.html"

    # Дефолтная зона для демо: вертикальная линия посередине кадра 960×540, снизу
    # вверх — движение слева направо засчитывается как вход (см.
    # sample.mp4 от generate_sample_video.py). Подсказка пользователю что вставить.
    DEMO_DEFAULT_ZONE = {
        "line": [[480, 490], [480, 50]],
        "frame_size": [960, 540],
    }

    def _demo_dataset(self):
        """
        Читает data/demo_videos/demo_dataset_manifest.json и помечает каждое
        видео available=True если файл существует. Если manifest отсутствует
        или сломан — возвращает пустой список (UI просто скроет блок).
        """
        from pathlib import Path

        from django.conf import settings as dj_settings

        base_dir = Path(getattr(dj_settings, "BASE_DIR", "."))
        manifest_path = base_dir / "data" / "demo_videos" / "demo_dataset_manifest.json"
        media_root = Path(getattr(dj_settings, "MEDIA_ROOT", "media"))
        items: list[dict] = []
        if manifest_path.exists():
            try:
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)
            except Exception:
                manifest = {}
            for it in (manifest.get("real_videos") or []):
                path = base_dir / "data" / "demo_videos" / it.get("relative_path", "")
                items.append({
                    "id": it.get("id"),
                    "scenario": it.get("scenario"),
                    "animal_type": it.get("animal_type"),
                    "license": it.get("license"),
                    "attribution": it.get("attribution"),
                    "notes": it.get("notes"),
                    "available": path.exists(),
                    "source": "real",
                })
            for it in (manifest.get("synthetic_videos") or []):
                path = media_root / "cv_demo" / f"{it.get('id')}.mp4"
                items.append({
                    "id": it.get("id"),
                    "scenario": it.get("scenario"),
                    "animal_type": "sheep",
                    "license": "synthetic (project)",
                    "attribution": "АСТРА",
                    "notes": it.get("notes"),
                    "available": path.exists(),
                    "source": "synthetic",
                    "generate_cmd": it.get("command"),
                })
        return items

    def get(self, request):
        tenant = _tenant(request)
        videos = []
        species_list = Species.objects.all().order_by("name") if tenant else []
        models_qs = ModelVersion.objects.visible_to(tenant).filter(
            task__in=[ModelVersion.Task.DETECTION, ModelVersion.Task.SEGMENTATION, ModelVersion.Task.COUNTING],
        ).order_by("-created_at") if tenant else []
        if tenant:
            videos = UploadedVideo.objects.filter(tenant=tenant).select_related(
                "model_version", "species", "uploaded_by",
            ).order_by("-created_at")[:50]
        demo_items = self._demo_dataset() if tenant else []
        return render(request, self.template_name, {
            "videos": videos,
            "species_list": species_list,
            "models": models_qs,
            "modes": UploadedVideo.Mode.choices,
            "directions": CountingSession.Direction.choices,
            "default_zone_json": json.dumps(self.DEMO_DEFAULT_ZONE, ensure_ascii=False),
            "demo_items": demo_items,
            "demo_items_count_available": sum(1 for it in demo_items if it["available"]),
            # предел загрузки — тот же в nginx (CV_VIDEO_MAX_SIZE_MB, nginx/nginx.conf)
            "max_upload_mb": settings.CV_VIDEO_MAX_SIZE_MB,
        })


class VideoProcessingView(_PageAccess, View):
    template_name = "cv/video_processing.html"

    def get(self, request, video_id):
        tenant = _tenant(request)
        try:
            uv = UploadedVideo.objects.select_related(
                "model_version", "species", "counting_session", "uploaded_by",
            ).get(pk=video_id)
        except UploadedVideo.DoesNotExist as exc:
            raise Http404 from exc
        if uv.tenant_id != getattr(tenant, "id", None):
            return HttpResponseForbidden(gettext("Доступ запрещён."))
        events = []
        if uv.counting_session is not None:
            events = uv.counting_session.events.order_by("occurred_at")[:200]
        difficult = uv.difficult_frames.order_by("-created_at")[:50]
        return render(request, self.template_name, {
            "video": uv,
            "events": events,
            "difficult": difficult,
        })


class DifficultFramesView(_PageAccess, View):
    template_name = "cv/difficult_frames.html"

    def get(self, request):
        tenant = _tenant(request)
        if not tenant:
            return render(request, self.template_name, {"frames": [], "reasons": DifficultFrame.Reason.choices})
        qs = DifficultFrame.objects.filter(tenant=tenant).select_related(
            "uploaded_video", "counting_session", "model_version",
        ).order_by("-created_at")
        reason = request.GET.get("reason")
        if reason:
            qs = qs.filter(reason=reason)
        only_unreviewed = request.GET.get("unreviewed") in ("1", "true")
        if only_unreviewed:
            qs = qs.filter(is_reviewed=False)
        return render(request, self.template_name, {
            "frames": qs[:200],
            "reasons": DifficultFrame.Reason.choices,
            "active_reason": reason,
            "only_unreviewed": only_unreviewed,
        })
