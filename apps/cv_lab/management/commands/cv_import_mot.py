"""manage.py cv_import_mot — ролик с разметкой MOT → набор лаборатории CV.

Кадры с рамками и тегами — для оценки по кадрам; видео с линией и эталоном
прохода из треков — для оценки подсчёта на проходе. Отчёт (эталон, ошибка
правила зоны и трекера на эталонных рамках) пишется в --report.

Пример (ролик ICAERUS, овцы идут сверху вниз через линию y = 540):
    python manage.py cv_import_mot --lab-session <uuid> --dataset-name "ICAERUS test" \\
        --video data/external/icaerus-sheep-gate/.../Videos/crop_23.11.23-13.MP4 \\
        --mot data/external/icaerus-sheep-gate/.../MOT1.1/MOT1.1_crop_23.11.23-13.zip \\
        --line 0,540,1440,540 --tag altitude_5m --tag gate_5m --dense-threshold 30
"""
from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from ...importers.mot_video import import_mot_video, read_mot_text
from ...models import LabDataset, LabSession


def _line(text: str | None):
    if not text:
        return None
    parts = [float(v) for v in text.split(",")]
    if len(parts) != 4:
        raise CommandError("--line: ожидается x1,y1,x2,y2")
    return [[parts[0], parts[1]], [parts[2], parts[3]]]


class Command(BaseCommand):
    help = "Импортировать видео с разметкой MOT в набор лаборатории CV (кадры, рамки, эталон прохода)."

    def add_arguments(self, parser):
        parser.add_argument("--lab-session", required=True, help="UUID сессии лаборатории.")
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--dataset", help="UUID существующего набора.")
        target.add_argument("--dataset-name", help="Создать набор с этим названием.")
        parser.add_argument("--video", required=True)
        parser.add_argument("--mot", required=True, help="gt.txt или ZIP-экспорт CVAT с gt/gt.txt.")
        parser.add_argument("--every", type=int, default=1, help="Брать каждый N-й кадр.")
        parser.add_argument("--max-frames", type=int, default=None)
        parser.add_argument("--line", help="Линия подсчёта x1,y1,x2,y2 (пиксели кадра).")
        parser.add_argument("--direction", default="into_pen", choices=["into_pen", "out_of_pen"])
        parser.add_argument("--tag", action="append", default=[], dest="tags")
        parser.add_argument("--dense-threshold", type=int, default=None,
                            help="Кадр с числом рамок не меньше порога получает тег dense, иначе sparse.")
        parser.add_argument("--report", help="Куда записать JSON-отчёт импорта.")

    def handle(self, *args, **opts):
        session = LabSession.objects.filter(pk=opts["lab_session"]).first()
        if session is None:
            raise CommandError("Сессия лаборатории не найдена.")
        for key in ("video", "mot"):
            if not Path(opts[key]).is_file():
                raise CommandError(f"--{key}: файл не найден: {opts[key]}")
        if opts["dataset"]:
            dataset = LabDataset.objects.filter(pk=opts["dataset"], lab_session=session).first()
            if dataset is None:
                raise CommandError("Набор не найден в этой сессии.")
        else:
            dataset = LabDataset.objects.create(lab_session=session, name=opts["dataset_name"],
                                                source_kind=LabDataset.SourceKind.MOT_VIDEO)
        try:
            result = import_mot_video(
                dataset=dataset, video_path=opts["video"], mot_text=read_mot_text(opts["mot"]),
                every_n=opts["every"], max_frames=opts["max_frames"], line=_line(opts["line"]),
                direction_mode=opts["direction"], tags=opts["tags"], dense_threshold=opts["dense_threshold"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        result["dataset"] = str(dataset.id)
        if opts["report"]:
            Path(opts["report"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        ref = (result["passage"] or {}).get("reference") or {}
        self.stdout.write(self.style.SUCCESS(
            f"Набор {dataset.id}: кадров {result['items']}, рамок {result['boxes']}"
            + (f", эталон прохода in={ref['count_in']} out={ref['count_out']}" if ref else "")))
