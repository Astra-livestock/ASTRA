#!/usr/bin/env python
"""
experiment_lovo_table.py — сводка перекрёстной проверки «один ролик — тест» (LOVO) по ICAERUS.

Читает ZIP cv_evaluate каждого фолда и JSON абляций прохода
(scripts/experiment_passage.py) и пишет таблицу CSV и JSON:
  data/experiments/icaerus/lovo/lovo_summary.{csv,json}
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
EXP = ROOT / "data" / "experiments" / "icaerus"
FOLDS = ("8", "10", "12", "13")
METRICS = ("count_mae", "count_mape", "precision", "recall", "map_50", "map_50_95", "latency_p50_ms")


def _zip_for(fold: str, model: str) -> Path:
    if fold == "13":
        return EXP / f"eval-finetuned-{model}-v13.zip"
    return EXP / "lovo" / f"eval-finetuned-{model}-v{fold}.zip"


def _summary(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        rows = list(csv.DictReader(io.TextIOWrapper(z.open("summary.csv"), "utf-8-sig")))
    return rows[0]


def build() -> dict:
    rows = []
    for model in ("n", "s"):
        for fold in FOLDS:
            s = _summary(_zip_for(fold, model))
            p = json.loads((EXP / "ablation" / f"passage-v{fold}-fold{fold}-yolo11{model}.json").read_text("utf-8"))
            ref = p["reference"]["count_in"] + p["reference"]["count_out"]
            row = {"model": f"YOLO11{model}", "test_video": fold, "frames": int(s["n_frames"]),
                   **{k: float(s[k]) for k in METRICS}, "passage_ref": ref}
            for r in p["rows"]:
                key = f"step{r['frame_skip']}_{r['tracker']}"
                row[f"{key}_pred"] = r["count_in"] + r["count_out"]
                row[f"{key}_abs_err"] = r["abs_error_total"]
            rows.append(row)
    agg = {}
    for model in ("YOLO11n", "YOLO11s"):
        sub = [r for r in rows if r["model"] == model]
        agg[model] = {k: {"mean": statistics.mean(r[k] for r in sub), "sd": statistics.stdev(r[k] for r in sub)}
                      for k in METRICS}
        for key in [k for k in sub[0] if k.endswith("_abs_err")]:
            agg[model][key.replace("_abs_err", "_sum_abs_err")] = sum(r[key] for r in sub)
        agg[model]["passage_ref_total"] = sum(r["passage_ref"] for r in sub)
    out = EXP / "lovo"
    out.mkdir(parents=True, exist_ok=True)
    with (out / "lovo_summary.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    result = {"rows": rows, "aggregate": agg}
    (out / "lovo_summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


if __name__ == "__main__":
    json.dump(build()["aggregate"], sys.stdout, ensure_ascii=False, indent=2)
