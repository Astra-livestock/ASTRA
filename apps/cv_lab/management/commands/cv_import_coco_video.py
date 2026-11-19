"""manage.py cv_import_coco_video — ролик с покадровой разметкой COCO → набор лаборатории CV.

Пример (AUTH-Sheep, 50 кадров с seed 0, уменьшение 4K до 1920 по длинной стороне):
    python manage.py cv_import_coco_video --lab-session <uuid> --dataset-name "AUTH-Sheep video1" \\
        --video data/external/auth-sheep/video1.mp4 \\
        --coco data/external/auth-sheep/video1_annotations_hbb.json \\
        --sample 50 --seed 0 --max-side 1920 --tag video1
"""
from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from ...importers.coco_video import import_coco_video
from ...models import LabDataset, LabSession


class Command(BaseCommand):
    help = "Импортировать выборку кадров видео с покадровой разметкой COCO в набор лаборатории CV."

    def add_arguments(self, parser):
        parser.add_argument("--lab-session", required=True, help="UUID сессии лаборатории.")
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--dataset", help="UUID существующего набора.")
        target.add_argument("--dataset-name", help="Создать набор с этим названием.")
        parser.add_argument("--video", required=True)
        parser.add_argument("--coco", required=True, help="JSON COCO, по изображению на кадр видео.")
        parser.add_argument("--class", action="append", default=[], dest="classes",
                            help="Целевой класс (можно несколько; по умолчанию sheep).")
        parser.add_argument("--sample", type=int, default=None, help="Сколько кадров выбрать (по умолчанию все).")
        parser.add_argument("--seed", type=int, default=0)
        parser.add_argument("--max-side", type=int, default=None, help="Уменьшить кадры до этой длинной стороны.")
        parser.add_argument("--tag", action="append", default=[], dest="tags")
        parser.add_argument("--report", help="Куда записать JSON-отчёт импорта.")

    def handle(self, *args, **opts):
        session = LabSession.objects.filter(pk=opts["lab_session"]).first()
        if session is None:
            raise CommandError("Сессия лаборатории не найдена.")
        for key in ("video", "coco"):
            if not Path(opts[key]).is_file():
                raise CommandError(f"--{key}: файл не найден: {opts[key]}")
        if opts["dataset"]:
            dataset = LabDataset.objects.filter(pk=opts["dataset"], lab_session=session).first()
            if dataset is None:
                raise CommandError("Набор не найден в этой сессии.")
        else:
            dataset = LabDataset.objects.create(lab_session=session, name=opts["dataset_name"],
                                                source_kind=LabDataset.SourceKind.COCO_VIDEO)
        try:
            result = import_coco_video(
                dataset=dataset, video_path=opts["video"],
                coco=json.loads(Path(opts["coco"]).read_text(encoding="utf-8")),
                classes=tuple(opts["classes"]) or ("sheep",), sample=opts["sample"], seed=opts["seed"],
                max_side=opts["max_side"], tags=opts["tags"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        result["dataset"] = str(dataset.id)
        if opts["report"]:
            Path(opts["report"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(
            f"Набор {dataset.id}: кадров {result['items']}, рамок {result['boxes']}, "
            f"с другими видами {result['items_with_other_species']}"))
