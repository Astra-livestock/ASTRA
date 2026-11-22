from __future__ import annotations

import json

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.translation import gettext
from django.views import View

from apps.accounts.decorators import RbacViewMixin
from apps.accounts.permissions import user_has_permission
from apps.cameras.models import Capture
from apps.core.models import HousingGroup, Species

from .models import (
    CountingCorrection,
    CountingSession,
    DifficultFrame,
    HeadcountReconciliation,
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
            "groups": HousingGroup.objects.filter(tenant=tenant).order_by("name") if tenant else [],
            "purposes": CountingSession.Purpose.choices,
        })


def _review_video_url(session) -> str:
    """Видео, по которому проверяющий находит события: с разметкой, иначе исходное."""
    uv = UploadedVideo.objects.filter(counting_session=session).first()
    if uv is None:
        return ""
    if uv.overlay_video_path:
        return f"{settings.MEDIA_URL}{uv.overlay_video_path}"
    return uv.file.url if uv.file else ""


class CountingDetailView(_PageAccess, View):
    template_name = "cv/counting_detail.html"

    def get(self, request, session_id):
        tenant = _tenant(request)
        try:
            session = CountingSession.objects.select_related(
                "camera", "species", "location", "target_group", "model_version", "reviewer", "operator",
            ).get(pk=session_id)
        except CountingSession.DoesNotExist as exc:
            raise Http404 from exc
        if session.tenant_id != getattr(tenant, "id", None):
            return HttpResponseForbidden(gettext("Доступ запрещён."))
        events = session.events.order_by("occurred_at")
        corrections = session.corrections.select_related("corrected_by").order_by("-created_at")
        independent = tenant.require_independent_count_review and session.operator_id == request.user.id
        can_review = user_has_permission(request.user, "cv:write") and not independent
        reconciliation = HeadcountReconciliation.objects.filter(session=session).first()
        return render(request, self.template_name, {
            "session": session,
            "video_url": _review_video_url(session),
            "reconciliation": reconciliation,
            "events": events,
            "corrections": corrections,
            "can_review": can_review,
            "blocked_by_independent_review": independent,
            "pipeline_params_json": json.dumps(session.pipeline_params or {}, ensure_ascii=False, indent=2),
        })


class ReconciliationListView(_PageAccess, View):
    """Сверки подтверждённых подсчётов с учётом: открытые расхождения сверху."""

    template_name = "cv/reconciliations.html"

    def get(self, request):
        tenant = _tenant(request)
        state = request.GET.get("status", "")
        qs = HeadcountReconciliation.objects.filter(tenant=tenant).select_related("target_group", "session")
        if state in HeadcountReconciliation.Status.values:
            qs = qs.filter(status=state)
        counts = {
            s: HeadcountReconciliation.objects.filter(tenant=tenant, status=s).count()
            for s in HeadcountReconciliation.Status.values
        }
        return render(request, self.template_name, {
            "reconciliations": qs.order_by("-created_at")[:200],
            "state": state,
            "statuses": HeadcountReconciliation.Status.choices,
            "counts": counts,
        })


class ReconciliationDetailView(_PageAccess, View):
    """Карточка сверки: снимок учёта, расхождение и его разбор."""

    template_name = "cv/reconciliation_detail.html"

    def _get(self, request, recon_id):
        try:
            recon = HeadcountReconciliation.objects.select_related(
                "target_group", "session", "session__reviewer", "resolved_by",
            ).get(pk=recon_id)
        except HeadcountReconciliation.DoesNotExist as exc:
            raise Http404 from exc
        if recon.tenant_id != getattr(_tenant(request), "id", None):
            return None
        return recon

    def _candidates(self, recon):
        """События учёта, которыми можно объяснить расхождение: после снимка и за 30 дней до него."""
        from datetime import timedelta

        from django.db.models import Q

        from apps.events.models import CullingDecision, TransferRecord

        since = (recon.snapshot_at - timedelta(days=30)).date()
        group = recon.target_group
        transfers = TransferRecord.objects.filter(
            tenant=recon.tenant, is_effective=True, event_date__gte=since,
        ).filter(Q(from_group=group) | Q(to_group=group)).select_related("animal", "from_group", "to_group")
        snapshot_ids = [row["id"] for row in recon.registry_snapshot]
        cullings = CullingDecision.objects.filter(
            tenant=recon.tenant, is_effective=True, event_date__gte=since,
        ).filter(Q(animal_id__in=snapshot_ids) | Q(animal__current_group=group)).select_related("animal")
        return transfers.order_by("-event_date")[:100], cullings.order_by("-event_date")[:100]

    def _render(self, request, recon, error=""):
        transfers, cullings = self._candidates(recon)
        can_resolve = (
            recon.status == HeadcountReconciliation.Status.OPEN
            and user_has_permission(request.user, "cv:write")
            and user_has_permission(request.user, "transfer:write")
        )
        return render(request, self.template_name, {
            "recon": recon,
            "transfers": transfers,
            "cullings": cullings,
            "resolutions": HeadcountReconciliation.Resolution.choices,
            "can_resolve": can_resolve,
            "error": error,
        })

    def get(self, request, recon_id):
        recon = self._get(request, recon_id)
        if recon is None:
            return HttpResponseForbidden(gettext("Доступ запрещён."))
        return self._render(request, recon)

    def post(self, request, recon_id):
        from . import services

        recon = self._get(request, recon_id)
        if recon is None:
            return HttpResponseForbidden(gettext("Доступ запрещён."))
        if not user_has_permission(request.user, "transfer:write"):
            return HttpResponseForbidden(gettext("Нужно право на изменение учёта перемещений."))
        try:
            services.resolve_reconciliation(
                reconciliation=recon, user=request.user,
                resolution=request.POST.get("resolution", ""),
                note=request.POST.get("note", ""),
                transfer_ids=request.POST.getlist("transfer_ids"),
                culling_ids=request.POST.getlist("culling_ids"),
            )
        except (ValueError, DjangoValidationError) as exc:
            return self._render(request, recon, error=_error_text(exc))
        return redirect("cv:reconciliation_detail", recon_id=recon.pk)


def _error_text(exc) -> str:
    if isinstance(exc, DjangoValidationError):
        return gettext("Неверный идентификатор события.")
    return str(exc)


class ReviewQualityView(_PageAccess, View):
    """Качество проверки подсчётов: исходы, ожидание, величина правок, причины, сверка.

    ?days=N — период по дате передачи на проверку (по умолчанию 90, 0 — всё время);
    ?format=csv — выгрузка строк по сессиям.
    """

    template_name = "cv/review_quality.html"
    PERIODS = (7, 30, 90, 365, 0)

    def get(self, request):
        import csv
        from datetime import timedelta

        from django.http import HttpResponse
        from django.utils import timezone

        from .review_metrics import CSV_FIELDS, review_quality

        tenant = _tenant(request)
        try:
            days = int(request.GET.get("days", 90))
        except ValueError:
            days = 90
        days = days if days in self.PERIODS else 90
        since = timezone.now() - timedelta(days=days) if days else None
        data = review_quality(tenant, since)
        if request.GET.get("format") == "csv":
            resp = HttpResponse(content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="review-quality-{timezone.localdate():%Y%m%d}.csv"'
            resp.write("\ufeff")  # BOM: Excel открывает UTF-8 без искажений
            writer = csv.DictWriter(resp, fieldnames=CSV_FIELDS, lineterminator="\n")
            writer.writeheader()
            for row in data["rows"]:
                writer.writerow({**row, "reasons": ";".join(row["reasons"])})
            return resp
        outcome_labels = dict(CountingSession.ReviewOutcome.choices)
        reason_labels = dict(CountingCorrection.Reason.choices)
        overall = data["overall"]
        return render(request, self.template_name, {
            "data": data,
            "days": days,
            "periods": self.PERIODS,
            "outcome_rows": [(outcome_labels.get(k, gettext("Ожидает проверки")), v)
                             for k, v in sorted(overall["outcomes"].items())],
            "reason_rows": sorted(((reason_labels.get(k, k), v) for k, v in overall["reasons"].items()),
                                  key=lambda x: -x[1]),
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
            "groups": HousingGroup.objects.filter(tenant=tenant).order_by("name") if tenant else [],
            "purposes": CountingSession.Purpose.choices,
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
