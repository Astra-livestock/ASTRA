"""Веб-страницы лаборатории CV. Доступ — право cv_lab:write (администратор и владелец)."""
from __future__ import annotations

from django.conf import settings
from django.shortcuts import get_object_or_404, render
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView, View

from apps.accounts.decorators import permission_required
from apps.cv.models import ModelVersion

from .models import (
    LabDataset,
    LabDatasetItem,
    LabLiveSession,
    LabMetricSnapshot,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
    finite_json,
)
from .services.system_info import get_system_snapshot


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class LabHomeView(TemplateView):
    template_name = "cv_lab/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = _tenant(self.request)
        sessions = (
            LabSession.objects.filter(tenant=tenant)
            .order_by("-created_at")[:10]
            if tenant
            else []
        )
        ctx["recent_sessions"] = sessions
        snapshot = get_system_snapshot()
        ctx["snapshot"] = snapshot
        # Подпись карточки RAM собирается здесь: цепочка |add в шаблоне
        # теряла строку при сложении с числом и выводила « MB»
        cpu = snapshot.get("cpu") or {}
        used, total = cpu.get("ram_used_mb"), cpu.get("ram_total_mb")
        ctx["ram_text"] = f"{used:,.0f} / {total:,.0f} MB".replace(",", " ") if used and total else ""
        ctx["session_kinds"] = LabSession.Kind.choices
        return ctx


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class LabSessionListView(TemplateView):
    template_name = "cv_lab/session_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = _tenant(self.request)
        qs = (
            LabSession.objects.filter(tenant=tenant)
            .select_related("default_model_version", "created_by")
            .order_by("-created_at")
            if tenant
            else LabSession.objects.none()
        )
        kind = self.request.GET.get("kind")
        status = self.request.GET.get("status")
        if kind:
            qs = qs.filter(kind=kind)
        if status:
            qs = qs.filter(status=status)
        ctx["sessions"] = qs[:200]
        ctx["session_kinds"] = LabSession.Kind.choices
        ctx["session_statuses"] = LabSession.Status.choices
        ctx["filter_kind"] = kind or ""
        ctx["filter_status"] = status or ""
        return ctx


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class LabSessionDetailView(View):
    def get(self, request, pk):
        tenant = _tenant(request)
        session = get_object_or_404(LabSession, pk=pk, tenant=tenant)
        ctx = {
            "session": session,
            "audit_logs": session.audit_logs.select_related("user").order_by("-created_at")[:30],
            "datasets": session.datasets.order_by("-created_at"),
        }
        return render(request, "cv_lab/session_detail.html", ctx)


# ---------------------------------------------------------------------------
# Этап 2 — Датасеты
# ---------------------------------------------------------------------------
@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class DatasetListView(View):
    def get(self, request):
        tenant = _tenant(request)
        qs = LabDataset.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session").order_by("-created_at")
        session_id = request.GET.get("session")
        if session_id:
            qs = qs.filter(lab_session_id=session_id)
        ctx = {
            "datasets": qs[:200],
            "lab_sessions": LabSession.objects.filter(tenant=tenant).order_by("-created_at"),
            "filter_session": session_id or "",
        }
        return render(request, "cv_lab/datasets/list.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class DatasetDetailView(View):
    def get(self, request, pk):
        tenant = _tenant(request)
        dataset = get_object_or_404(LabDataset, pk=pk, lab_session__tenant=tenant)
        items = dataset.items.select_related("source_video").order_by("frame_index")
        ctx = {
            "dataset": dataset,
            "items": items[:200],
            "items_total": dataset.items.count(),
            "session": dataset.lab_session,
            # предел загрузки архива — тот же в nginx (CV_VIDEO_MAX_SIZE_MB)
            "max_upload_mb": settings.CV_VIDEO_MAX_SIZE_MB,
        }
        return render(request, "cv_lab/datasets/detail.html", ctx)


# ---------------------------------------------------------------------------
# Этап 5 — Live-сессии
# ---------------------------------------------------------------------------
@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class LiveListView(View):
    def get(self, request):
        tenant = _tenant(request)
        qs = LabLiveSession.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "camera", "model_version").order_by("-created_at")
        from apps.cameras.models import CameraDevice

        ctx = {
            "live_sessions": qs[:200],
            "lab_sessions": LabSession.objects.filter(tenant=tenant).order_by("-created_at"),
            "cameras": CameraDevice.objects.filter(tenant=tenant, is_active=True).order_by("kind"),
        }
        return render(request, "cv_lab/live/list.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class LiveDetailView(View):
    def get(self, request, pk):
        tenant = _tenant(request)
        sess = get_object_or_404(LabLiveSession, pk=pk, lab_session__tenant=tenant)
        ctx = {
            "live_session": sess,
            "session": sess.lab_session,
        }
        return render(request, "cv_lab/live/detail.html", ctx)


# ---------------------------------------------------------------------------
# Этап 7 — Дообучение
# ---------------------------------------------------------------------------
@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class TrainingListView(View):
    def get(self, request):
        tenant = _tenant(request)
        qs = LabTrainingJob.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "base_model_version", "dataset", "output_model_version").order_by("-created_at")
        ctx = {
            "jobs": qs[:200],
            "lab_sessions": LabSession.objects.filter(tenant=tenant).order_by("-created_at"),
            "datasets": LabDataset.objects.filter(lab_session__tenant=tenant).order_by("-created_at"),
            "models_count": ModelVersion.objects.visible_to(tenant).count(),
        }
        return render(request, "cv_lab/training/list.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class TrainingDetailView(View):
    def get(self, request, pk):
        tenant = _tenant(request)
        job = get_object_or_404(LabTrainingJob, pk=pk, lab_session__tenant=tenant)
        metrics = list(LabTrainingMetric.objects.filter(job=job).order_by("epoch"))
        ctx = {
            "job": job,
            "session": job.lab_session,
            "metrics": metrics,
            # Данные для графика: в шаблоне — json_script (JSON с экранированием).
            "metrics_json": finite_json([
                {"epoch": m.epoch, "train_loss": m.train_loss, "val_loss": m.val_loss,
                 "map_50": m.map_50, "map_50_95": m.map_50_95}
                for m in metrics
            ]),
        }
        return render(request, "cv_lab/training/detail.html", ctx)


# ---------------------------------------------------------------------------
# Этап 3 — Прогоны
# ---------------------------------------------------------------------------
@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class RunListView(View):
    def get(self, request):
        tenant = _tenant(request)
        qs = LabRun.objects.filter(
            lab_session__tenant=tenant
        ).select_related("lab_session", "dataset", "model_version").order_by("-created_at")
        session_id = request.GET.get("session")
        if session_id:
            qs = qs.filter(lab_session_id=session_id)
        ctx = {
            "runs": qs[:200],
            "lab_sessions": LabSession.objects.filter(tenant=tenant).order_by("-created_at"),
            "filter_session": session_id or "",
            "datasets": LabDataset.objects.filter(lab_session__tenant=tenant).order_by("-created_at"),
            "model_versions_count": ModelVersion.objects.visible_to(tenant).count() if tenant else 0,
        }
        return render(request, "cv_lab/runs/list.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class RunDetailView(View):
    def get(self, request, pk):
        tenant = _tenant(request)
        run = get_object_or_404(LabRun, pk=pk, lab_session__tenant=tenant)
        metrics = {snap.kind: snap.data_json for snap in LabMetricSnapshot.objects.filter(run=run)}
        ctx = {
            "run": run,
            "session": run.lab_session,
            "metrics": metrics,
            "metrics_json": finite_json(metrics),  # для JS: json_script в шаблоне
        }
        return render(request, "cv_lab/runs/detail.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class RunCompareView(View):
    """Сравнение прогонов на одном наборе: сводная таблица и парное сравнение по кадрам."""

    def get(self, request):
        import uuid

        from django.http import Http404

        from .services.evidence import compare_runs

        tenant = _tenant(request)
        try:
            ids = list(dict.fromkeys(uuid.UUID(x.strip()) for x in request.GET.get("runs", "").split(",") if x.strip()))
        except ValueError as exc:
            raise Http404 from exc
        found = {r.id: r for r in LabRun.objects.filter(lab_session__tenant=tenant, id__in=ids)
                 .select_related("model_version", "dataset", "lab_session")}
        if not ids or len(found) != len(ids):
            raise Http404
        runs = [found[i] for i in ids]
        error = None
        comparison = None
        try:
            comparison = compare_runs(runs)
        except ValueError as exc:
            error = str(exc)
        names = {str(r.id): f"{r.model_version.name} {r.model_version.version}" for r in runs}
        if comparison:
            for row in comparison["paired_vs_baseline"]:
                row["run_name"] = names[row["run"]]
            tags = sorted({t for by in comparison["by_tag"].values() for t in by})
            tag_rows = [
                {"tag": t, "cells": [comparison["by_tag"][str(r.id)].get(t) for r in runs]} for t in tags
            ]
        else:
            tag_rows = []
        ctx = {
            "runs": runs,
            "comparison": comparison,
            "tag_rows": tag_rows,
            "baseline_name": names[str(runs[0].id)],
            "error": error,
            "runs_param": ",".join(str(i) for i in ids),
        }
        return render(request, "cv_lab/runs/compare.html", ctx)


@method_decorator(permission_required("cv_lab:write"), name="dispatch")
class DatasetAnnotatorView(View):
    """Konva-аннотатор: одна страница для одного LabDatasetItem.

    Навигация по соседним кадрам реализуется через query-параметр `item_idx`
    или прямой URL.
    """

    def get(self, request, pk, item_id):
        tenant = _tenant(request)
        dataset = get_object_or_404(LabDataset, pk=pk, lab_session__tenant=tenant)
        item = get_object_or_404(LabDatasetItem, pk=item_id, dataset=dataset)

        # Соседние кадры — для prev/next-навигации.
        all_ids = list(dataset.items.order_by("frame_index").values_list("id", flat=True))
        idx = all_ids.index(item.id)  # item заведомо из этого датасета
        prev_id = all_ids[idx - 1] if idx > 0 else None
        next_id = all_ids[idx + 1] if idx + 1 < len(all_ids) else None

        annotations = list(item.annotations.all().order_by("id"))
        ctx = {
            "dataset": dataset,
            "item": item,
            "session": dataset.lab_session,
            "annotations": annotations,
            "classes_json": dataset.classes_json,  # список классов в HTML (автоэкранирование)
            # Данные разметчика: в шаблоне — json_script. Имена классов приходят
            # из импортированных датасетов, поэтому только JSON с экранированием.
            "annotator_data": {
                "item_id": str(item.id),
                "image_url": item.image.url if item.image else "",
                "width": item.width,
                "height": item.height,
                "classes": dataset.classes_json or [],
                "annotations": [
                    {"id": str(a.id), "class_id": a.class_id, "class_name": a.class_name, "bbox_json": a.bbox_json}
                    for a in annotations
                ],
            },
            "prev_id": prev_id,
            "next_id": next_id,
            "item_index": idx + 1,
            "items_total": len(all_ids),
        }
        return render(request, "cv_lab/datasets/annotator.html", ctx)
