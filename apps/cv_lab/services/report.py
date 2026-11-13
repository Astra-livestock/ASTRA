"""PDF-отчёт по LabRun.

HTML → PDF через weasyprint (уже в requirements). Графики — серверный рендер
через matplotlib/seaborn в PNG, встраиваются как base64.
"""
from __future__ import annotations

import base64
import io
import logging
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.utils.translation import gettext

from ..models import LabMetricSnapshot, LabRun

logger = logging.getLogger(__name__)


def _png_from_pr_curve(pr: dict) -> str:
    """matplotlib → base64 PNG для PR-кривой."""
    if not pr or not pr.get("available"):
        return ""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(5, 4), dpi=120)
    ax.plot(pr["recall"], pr["precision"], color="#1976d2", linewidth=2)
    ax.fill_between(pr["recall"], 0, pr["precision"], alpha=0.2, color="#1976d2")
    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_title(f"PR-curve (AP={pr.get('average_precision', 0):.3f})")
    ax.grid(True, alpha=0.3)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _png_from_confusion_matrix(cm: dict, classes: list[dict]) -> str:
    """seaborn heatmap → PNG."""
    if not cm:
        return ""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import seaborn as sns

    matrix = np.array(cm["matrix"])
    labels = [c["name"] for c in classes] + [cm.get("extra_label", "bg")]
    fig, ax = plt.subplots(figsize=(5, 4), dpi=120)
    sns.heatmap(matrix, annot=True, fmt="d", cmap="Greens", xticklabels=labels,
                yticklabels=labels, ax=ax, cbar=False)
    ax.set_xlabel("Predicted")
    ax.set_ylabel("GT")
    ax.set_title("Confusion matrix")
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _png_from_confidence_hist(beh: dict) -> str:
    if not beh or not beh.get("available"):
        return ""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ch = beh.get("confidence_histogram") or {}
    edges = ch.get("edges", [])
    counts = ch.get("counts", [])
    if not edges or not counts:
        return ""
    fig, ax = plt.subplots(figsize=(5, 3), dpi=120)
    centers = [(edges[i] + edges[i + 1]) / 2 for i in range(len(counts))]
    ax.bar(centers, counts, width=(edges[1] - edges[0]) if len(edges) > 1 else 0.05, color="#fb8c00")
    ax.set_xlabel("Confidence")
    ax.set_ylabel(gettext("# детекций"))
    ax.set_title("Confidence histogram")
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def render_run_pdf(run_id) -> str:
    """Сгенерировать PDF-отчёт для LabRun. Возвращает relative-path в MEDIA_ROOT."""
    from weasyprint import HTML

    run = LabRun.objects.select_related("model_version", "dataset", "lab_session").get(pk=run_id)
    metrics = {snap.kind: snap.data_json for snap in LabMetricSnapshot.objects.filter(run=run)}
    det = metrics.get("detection") or {}
    tech = metrics.get("technical") or {}
    beh = metrics.get("behavioral") or {}

    classes = det.get("classes") or (run.dataset.classes_json if run.dataset is not None else [])
    images = {
        "pr_curve": _png_from_pr_curve(det.get("pr_curve") or {}),
        "confusion_matrix": _png_from_confusion_matrix(det.get("confusion_matrix") or {}, classes),
        "confidence_hist": _png_from_confidence_hist(beh),
    }
    html = render_to_string(
        "cv_lab/reports/run.html",
        {"run": run, "metrics": metrics, "det": det, "tech": tech, "beh": beh, "images": images},
    )

    rel_dir = f"cv_lab/reports/{run.id}"
    abs_dir = Path(settings.MEDIA_ROOT) / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"{rel_dir}/report.pdf"
    abs_path = abs_dir / "report.pdf"
    HTML(string=html).write_pdf(str(abs_path))

    run.refresh_from_db()
    # Сохраним путь в summary
    if run.summary_json is None:
        run.summary_json = {}
    run.summary_json["report_pdf_path"] = rel_path
    run.save(update_fields=["summary_json", "updated_at"])
    return rel_path
