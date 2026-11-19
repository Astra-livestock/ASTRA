"""manage.py cv_evaluate — воспроизводимая оценка моделей на наборе лаборатории CV.

Прогоняет одну или несколько моделей на одном LabDataset синхронно (без
Celery), с одинаковыми параметрами, и пишет ZIP с материалами: манифест
(версии, железо, SHA-256 весов, отпечаток набора), сводку, подсчёт по
кадрам, все метрики и сравнение с первой моделью.

Пример:
    python manage.py cv_evaluate --dataset <uuid> \\
        --model <uuid-yolo11n> --model <uuid-yolo11n-ft> \\
        --params '{"keep_classes": [18], "class_map": {"18": 0}, "count_conf": 0.25}' \\
        --out evaluation.zip
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone as dj_tz

from apps.cv.models import ModelVersion

from ...models import LabCountingGT, LabDataset, LabRun
from ...services.counting_runner import evaluate_counting_for_run
from ...services.evidence import build_evidence_zip
from ...services.runner import execute_lab_run


class Command(BaseCommand):
    help = "Оценить модели на наборе лаборатории CV и выгрузить ZIP с материалами."

    def add_arguments(self, parser):
        parser.add_argument("--dataset", required=True, help="UUID набора (LabDataset).")
        parser.add_argument("--model", action="append", required=True, dest="models",
                            help="UUID модели (ModelVersion); можно несколько, первая — базовая.")
        parser.add_argument("--params", default="{}", help="JSON параметров прогона (одинаковые для всех моделей).")
        parser.add_argument("--out", required=True, help="Путь к выходному ZIP.")
        parser.add_argument("--seed", type=int, default=0, help="Seed генераторов случайных чисел.")

    def handle(self, *args, **opts):
        try:
            params = json.loads(opts["params"])
        except json.JSONDecodeError as exc:
            raise CommandError(f"--params: не JSON ({exc})") from exc
        if not isinstance(params, dict):
            raise CommandError("--params: ожидается JSON-объект.")
        dataset = LabDataset.objects.select_related("lab_session").filter(pk=opts["dataset"]).first()
        if dataset is None:
            raise CommandError(f"Набор {opts['dataset']} не найден.")
        tenant = dataset.lab_session.tenant
        models = []
        for mid in opts["models"]:
            mv = ModelVersion.objects.visible_to(tenant).filter(pk=mid).first()
            if mv is None:
                raise CommandError(f"Модель {mid} не найдена или недоступна хозяйству набора.")
            models.append(mv)

        seed = int(opts["seed"])
        params = {**params, "seed": seed}
        has_counting_gt = LabCountingGT.objects.filter(dataset=dataset).exists()
        has_items = dataset.items.exists()
        if not has_items and not has_counting_gt:
            raise CommandError("В наборе нет ни кадров, ни эталона подсчёта.")
        runs = []
        for mv in models:
            random.seed(seed)
            try:
                import numpy as np

                np.random.seed(seed)
            except ImportError:  # pragma: no cover — numpy входит в зависимости
                pass
            run = LabRun.objects.create(lab_session=dataset.lab_session, dataset=dataset, model_version=mv,
                                        kind=LabRun.Kind.OFFLINE_DATASET, params_json=params)
            self.stdout.write(f"{mv.name} {mv.version}: прогон {run.id}")
            if has_items:
                execute_lab_run(run.id)
            else:
                # Набор только с эталоном прохода по видео: кадровой оценки нет.
                now = dj_tz.now()
                LabRun.objects.filter(pk=run.pk).update(status=LabRun.Status.COMPLETED, progress_pct=100,
                                                        started_at=now, finished_at=now)
            if has_counting_gt:
                evaluate_counting_for_run(run.id)
            run.refresh_from_db()
            s = run.summary_json or {}
            self.stdout.write(f"  MAE={s.get('count_mae')} MAPE={s.get('count_mape')} "
                              f"mAP@0.5={s.get('map_50')} P={s.get('precision')} R={s.get('recall')}")
            runs.append(run)

        out = Path(opts["out"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(build_evidence_zip(runs))
        self.stdout.write(self.style.SUCCESS(f"Материалы: {out}"))
