#!/usr/bin/env python
"""
experiment_generations.py — сводка сравнения поколений YOLO (YOLOv5u, v8, v10, 11, 26; n/s/m).

Читает результаты из data/experiments/gen/ (порядок получения — docs/CV.md,
раздел 4.7): для каждой модели и каждого фолда перекрёстной проверки по
роликам ICAERUS — ZIP cv_evaluate тестового ролика и внешних наборов,
JSON абляций прохода (scripts/experiment_passage.py) и train.json; для
предобученных на COCO моделей — те же файлы по ролику 13.

Пишет data/experiments/gen/summary/:
  runs.csv          — одна строка на (модель, фолд, набор): метрики сводки ZIP;
                      проход сюда не входит: он считается по кэшу детекций
                      текущим кодом и лежит в passage.csv;
  passage.csv       — проход: модель, фолд, шаг кадров, трекер, ошибка;
  models.csv        — модель: среднее ± SD по четырём тестовым роликам,
                      суммарная ошибка прохода по 160 пересечениям, внешние наборы;
  undercount.json   — проверка заранее заданного порога признака недосчёта
                      (доля слабых рамок ≥ 15 %) на всех парах модель × набор
                      и ROC AUC доли слабых рамок по кадрам;
  summary.json      — всё вместе.
Цифры статьи берутся только из этих файлов.
"""
from __future__ import annotations

import csv
import io
import json
import statistics
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / "data" / "experiments" / "gen"
FOLDS = ("8", "10", "12", "13")
GENERATIONS = (("yolov5", "u"), ("yolov8", ""), ("yolov10", ""), ("yolo11", ""), ("yolo26", ""))
SIZES = ("n", "s", "m")
MODELS = tuple(f"{g}{s}{suffix}" for g, suffix in GENERATIONS for s in SIZES)
EXTERNAL = ("auth-sheep", "sc-nadir", "sc-oblique", "goats-155342", "goats-175232", "goats-085723",
            "goats-173449-oblique", "goats-152825")
GOATS = tuple(e for e in EXTERNAL if e.startswith("goats-"))
METRICS = ("count_mae", "count_rmse", "count_bias", "count_mape", "precision", "recall", "f1",
           "map_50", "map_50_95", "count_weak_share", "count_no_candidate_images")
WARN_SHARE = 0.15        # порог признака недосчёта в АСТРА (CV_UNDERCOUNT_WARN_SHARE), задан заранее
UNDERCOUNT_RATIO = 0.10  # набор «недосчитан», если модель насчитала меньше 90 % эталона
FRAME_MARGIN = 2         # кадр «недосчитан», если эталон − найдено > 2
NMS_FREE = ("yolov10", "yolo26")  # головы без NMS (экспорт yolo_end2end)


def label(model: str) -> str:
    """yolov5nu → YOLOv5n-u, yolo11s → YOLO11s."""
    for g, suffix in GENERATIONS:
        if model.startswith(g):
            size = model[len(g):len(g) + 1]
            name = g.replace("yolov", "YOLOv").replace("yolo", "YOLO")
            return f"{name}{size}{'u' if suffix else ''}"
    return model


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def read_zip(path: Path) -> tuple[dict, list[dict]]:
    with zipfile.ZipFile(path) as z:
        summary = next(csv.DictReader(io.TextIOWrapper(z.open("summary.csv"), "utf-8-sig")))
        name = next((n for n in z.namelist() if n.endswith("per_image.csv")), None)
        frames = list(csv.DictReader(io.TextIOWrapper(z.open(name), "utf-8-sig"))) if name else []
    return summary, frames


def auc(scores: list[float], labels: list[bool]) -> float | None:
    """ROC AUC по Манну — Уитни (связи — половина)."""
    pos = [s for s, y in zip(scores, labels, strict=True) if y]
    neg = [s for s, y in zip(scores, labels, strict=True) if not y]
    if not pos or not neg:
        return None
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def _mean_sd(values: list[float]) -> dict:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": None, "sd": None, "n": 0}
    return {"mean": statistics.mean(vals), "sd": statistics.stdev(vals) if len(vals) > 1 else None, "n": len(vals)}


def collect() -> tuple[list[dict], list[dict], list[dict]]:
    runs, passage, frame_rows = [], [], []
    sources = [(m, f, GEN / f"fold{f}" / f"{m}-1280", "finetuned") for m in MODELS for f in FOLDS]
    sources += [(m, "13", GEN / "pretrained" / f"{m}-1280", "pretrained") for m in MODELS]
    for model, fold, d, kind in sources:
        if not d.is_dir():
            continue
        train = json.loads((d / "train.json").read_text("utf-8")) if (d / "train.json").is_file() else {}
        sets = [(f"clip{fold}", d / f"eval-v{fold}.zip")] + [(e, d / f"ext-{e}.zip") for e in EXTERNAL]
        for dataset, z in sets:
            if not z.is_file():
                continue
            s, frames = read_zip(z)
            row = {"model": model, "label": label(model), "kind": kind, "fold": fold, "dataset": dataset,
                   "n_frames": int(s["n_frames"]), **{k: _float(s.get(k)) for k in METRICS},
                   "gt_total": sum(int(r["gt"]) for r in frames), "pred_total": sum(int(r["pred"]) for r in frames),
                   "best_epoch": train.get("best_epoch")}
            runs.append(row)
            for r in frames:
                if "weak" in r and r["weak"] != "":
                    frame_rows.append({"model": model, "kind": kind, "fold": fold, "dataset": dataset,
                                       "gt": int(r["gt"]), "pred": int(r["pred"]), "weak": int(r["weak"])})
        p = d / f"passage-v{fold}.json"
        if p.is_file():
            data = json.loads(p.read_text("utf-8"))
            ref = data["reference"]["count_in"] + data["reference"]["count_out"]
            for r in data["rows"]:
                passage.append({"model": model, "label": label(model), "kind": kind, "fold": fold,
                                "frame_skip": r["frame_skip"], "tracker": r["tracker"], "reference": ref,
                                "pred": r["count_in"] + r["count_out"], "abs_error": r["abs_error_total"]})
    return runs, passage, frame_rows


def per_model(runs: list[dict], passage: list[dict]) -> list[dict]:
    out = []
    for model in MODELS:
        ft = [r for r in runs if r["model"] == model and r["kind"] == "finetuned"]
        if not ft:
            continue
        clips = [r for r in ft if r["dataset"].startswith("clip")]
        row: dict = {"model": model, "label": label(model), "folds": sorted({r["fold"] for r in clips})}
        for k in ("count_mae", "count_rmse", "map_50", "map_50_95", "precision", "recall", "count_weak_share"):
            row[f"clip_{k}"] = _mean_sd([r[k] for r in clips])
        for step in (1, 2, 3):
            for tracker in ("astra_iou", "astra_iou_scaled", "bytetrack"):
                sub = [p for p in passage if p["model"] == model and p["kind"] == "finetuned"
                       and p["frame_skip"] == step and p["tracker"] == tracker]
                if sub:
                    row[f"passage_step{step}_{tracker}"] = {
                        "abs_error_sum": sum(p["abs_error"] for p in sub),
                        "reference_sum": sum(p["reference"] for p in sub), "n_folds": len(sub)}
        for e in ("auth-sheep", "sc-nadir", "sc-oblique"):
            sub = [r for r in ft if r["dataset"] == e]
            for k in ("count_mae", "map_50", "recall", "count_weak_share"):
                row[f"{e}_{k}"] = _mean_sd([r[k] for r in sub])
        goats = [r for r in ft if r["dataset"] in GOATS]
        by_fold: dict[str, list[dict]] = {}
        for r in goats:
            by_fold.setdefault(r["fold"], []).append(r)
        # Козы — пять полётов: на фолд — взвешенное по кадрам среднее, затем среднее по фолдам
        row["goats_count_mae"] = _mean_sd([sum(r["count_mae"] * r["n_frames"] for r in rs) / sum(r["n_frames"] for r in rs)
                                           for rs in by_fold.values() if len(rs) == len(GOATS)])
        row["goats_recall"] = _mean_sd([statistics.mean(r["recall"] for r in rs)
                                        for rs in by_fold.values() if len(rs) == len(GOATS)])
        out.append(row)
    return out


def _confusion(pairs: list[dict]) -> dict:
    """Матрица ошибок предупреждения и производные доли (None, если знаменатель 0)."""
    tp = fp = fn = tn = 0
    for r in pairs:
        flagged = r["count_weak_share"] >= WARN_SHARE
        under = r["pred_total"] < (1 - UNDERCOUNT_RATIO) * r["gt_total"]
        tp += flagged and under
        fp += flagged and not under
        fn += under and not flagged
        tn += not flagged and not under
    def ratio(a, b):
        return a / b if b else None

    return {"pairs": len(pairs), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "sensitivity": ratio(tp, tp + fn), "specificity": ratio(tn, tn + fp), "ppv": ratio(tp, tp + fp)}


def _warning_group(r: dict) -> str:
    """Строка таблицы признака недосчёта: тестовые ролики — по виду модели, внешние наборы — по набору."""
    ds = r["dataset"]
    if ds.startswith("clip"):
        return f"icaerus-clips-{r['kind']}"
    return "goats" if ds.startswith("goats") else ds


def undercount(runs: list[dict], frame_rows: list[dict]) -> dict:
    """Порог 15 % не подбирается на этих данных: проверяется, как он разделяет наборы.

    by_group — по строкам таблицы статьи; by_head — отдельно для голов с NMS и
    без NMS (YOLOv10, YOLO26): у последних слабые кандидаты — это другие рамки
    модели, а не рамки, подавленные NMS. Пары модель × набор не независимы
    (одни и те же кадры, родственные модели)."""
    pairs = [r for r in runs if r["count_weak_share"] is not None and r["gt_total"] > 0]
    total = _confusion(pairs)
    tp, fp, fn, tn = total["tp"], total["fp"], total["fn"], total["tn"]
    by_group = {g: _confusion([r for r in pairs if _warning_group(r) == g])
                for g in sorted({_warning_group(r) for r in pairs})}
    def nms_free(r):
        return r["model"].startswith(NMS_FREE)

    by_head = {"nms": _confusion([r for r in pairs if not nms_free(r)]),
               "nms_free": _confusion([r for r in pairs if nms_free(r)])}
    by_head_group = {f"{h}:{g}": _confusion([r for r in pairs if _warning_group(r) == g and nms_free(r) == (h == "nms_free")])
                     for g in by_group for h in ("nms", "nms_free")}
    share = [r["weak"] / (r["weak"] + r["pred"]) if r["weak"] + r["pred"] else 1.0 for r in frame_rows]
    labels = [r["gt"] - r["pred"] > FRAME_MARGIN for r in frame_rows]
    by_dataset = {}
    for ds in sorted({r["dataset"].split("clip")[0] or "icaerus-clips" for r in frame_rows}):
        idx = [i for i, r in enumerate(frame_rows) if (r["dataset"].split("clip")[0] or "icaerus-clips") == ds]
        by_dataset[ds] = {"frames": len(idx), "undercounted": sum(labels[i] for i in idx),
                          "auc": auc([share[i] for i in idx], [labels[i] for i in idx])}
    return {
        "warn_share": WARN_SHARE, "undercount_ratio": UNDERCOUNT_RATIO, "frame_margin": FRAME_MARGIN,
        "pairs": len(pairs), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "sensitivity": total["sensitivity"], "specificity": total["specificity"], "ppv": total["ppv"],
        "by_group": by_group, "by_head": by_head, "by_head_group": by_head_group,
        "frames": len(frame_rows), "frames_undercounted": sum(labels),
        "frame_auc_all": auc(share, labels), "frame_auc_by_dataset": by_dataset,
    }


def _flat(row: dict) -> dict:
    """{"mean", "sd", "n"} и {"abs_error_sum", …} → отдельные столбцы."""
    out: dict = {}
    for k, v in row.items():
        if isinstance(v, dict):
            out.update({f"{k}_{sub}": val for sub, val in v.items()})
        else:
            out[k] = ";".join(v) if isinstance(v, list) else v
    return out


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    rows = [_flat(r) for r in rows]
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def build(out: Path = GEN / "summary") -> dict:
    runs, passage, frame_rows = collect()
    models = per_model(runs, passage)
    result = {"runs": runs, "passage": passage, "models": models, "undercount": undercount(runs, frame_rows)}
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / "runs.csv", runs)
    _write_csv(out / "passage.csv", passage)
    _write_csv(out / "models.csv", models)
    (out / "undercount.json").write_text(json.dumps(result["undercount"], ensure_ascii=False, indent=2), "utf-8")
    (out / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    return result


if __name__ == "__main__":
    res = build()
    json.dump({"runs": len(res["runs"]), "models": [m["label"] for m in res["models"]],
               "undercount": {k: v for k, v in res["undercount"].items() if k != "frame_auc_by_dataset"}},
              sys.stdout, ensure_ascii=False, indent=2)
