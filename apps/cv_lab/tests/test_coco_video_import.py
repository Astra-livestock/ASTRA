"""Импорт «видео + покадровая разметка COCO»: выборка с seed, масштаб, классы, теги."""
import json

import cv2
import numpy as np
import pytest
from django.core.management import CommandError, call_command

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv_lab.importers.coco_video import coco_frames, import_coco_video, sample_frames
from apps.cv_lab.models import LabAnnotation, LabDataset, LabSession

W, H, N = 80, 40, 6


@pytest.fixture
def lab(db, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    tenant = TenantFactory()
    return LabSession.objects.create(tenant=tenant, name="coco",
                                     created_by=UserFactory(tenant=tenant, role="admin"))


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "herd.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (W, H))
    for _ in range(N):
        writer.write(np.zeros((H, W, 3), dtype=np.uint8))
    writer.release()
    return path


def _coco():
    """Кадры 1..N; на каждом овца, на кадре 2 ещё коза, на кадре 3 — человек."""
    images = [{"id": 100 + f, "file_name": f"herd_{f}", "width": W, "height": H} for f in range(1, N + 1)]
    anns = [{"image_id": 100 + f, "category_id": 1, "bbox": [10, 4, 20, 10]} for f in range(1, N + 1)]
    anns += [{"image_id": 102, "category_id": 2, "bbox": [40, 4, 20, 10]},
             {"image_id": 103, "category_id": 3, "bbox": [60, 4, 10, 20]},
             {"image_id": 999, "category_id": 1, "bbox": [0, 0, 1, 1]}]
    cats = [{"id": 1, "name": "sheep"}, {"id": 2, "name": "goat"}, {"id": 3, "name": "human"}]
    return {"images": images, "annotations": anns, "categories": cats}


def test_coco_frames_and_sampling():
    boxes, others, n = coco_frames(_coco(), {"sheep"})
    assert n == N and boxes[1] == [(10.0, 4.0, 30.0, 14.0)]
    assert others == {2: {"goat"}, 3: {"human"}}
    assert sample_frames(5, None, 0) == [1, 2, 3, 4, 5] == sample_frames(5, 9, 0)
    picked = sample_frames(100, 10, 7)
    assert picked == sorted(picked) and len(picked) == 10 and picked == sample_frames(100, 10, 7)
    with pytest.raises(ValueError, match="номера кадра"):
        coco_frames({"images": [{"id": 1, "file_name": "frame_x.jpg"}]}, {"sheep"})


def test_import_scales_boxes_and_tags_other_species(lab, clip):
    ds = LabDataset.objects.create(lab_session=lab, name="herd")
    result = import_coco_video(dataset=ds, video_path=str(clip), coco=_coco(), max_side=40, tags=["v1"])
    assert result["items"] == N and result["boxes"] == N and result["items_with_other_species"] == 1
    item = ds.items.get(frame_index=1)  # кадр 2 — с козой
    assert (item.width, item.height) == (40, 20) and item.tags == ["v1", "other_species"]
    assert ds.items.get(frame_index=2).tags == ["v1"]  # человек — не «другой вид»
    box = LabAnnotation.objects.get(item=item).bbox_json
    assert box["abs"] == [5.0, 2.0, 15.0, 7.0]
    ds.refresh_from_db()
    assert ds.classes_json == [{"id": 0, "name": "sheep"}]


def test_import_sample_without_resize_keeps_existing_classes(lab, clip):
    ds = LabDataset.objects.create(lab_session=lab, name="herd", classes_json=[{"id": 0, "name": "ovis"}])
    result = import_coco_video(dataset=ds, video_path=str(clip), coco=_coco(), sample=2, seed=1, max_side=200)
    assert result["items"] == 2 and result["sampled_frames"] == sample_frames(N, 2, 1)
    assert ds.items.first().width == W
    ds.refresh_from_db()
    assert ds.classes_json == [{"id": 0, "name": "ovis"}]


def test_import_with_no_frames(lab, clip):
    ds = LabDataset.objects.create(lab_session=lab, name="empty")
    result = import_coco_video(dataset=ds, video_path=str(clip), coco={"images": [], "annotations": []})
    assert result["items"] == 0 and result["coco_frames"] == 0


def test_command(lab, clip, tmp_path):
    coco = tmp_path / "herd.json"
    coco.write_text(json.dumps(_coco()), encoding="utf-8")
    report = tmp_path / "report.json"
    call_command("cv_import_coco_video", "--lab-session", str(lab.id), "--dataset-name", "AUTH",
                 "--video", str(clip), "--coco", str(coco), "--sample", "3", "--report", str(report))
    ds = LabDataset.objects.get(name="AUTH")
    assert ds.source_kind == LabDataset.SourceKind.COCO_VIDEO and ds.items.count() == 3
    assert json.loads(report.read_text(encoding="utf-8"))["dataset"] == str(ds.id)
    call_command("cv_import_coco_video", "--lab-session", str(lab.id), "--dataset", str(ds.id),
                 "--video", str(clip), "--coco", str(coco), "--class", "goat", "--max-side", "40")
    assert ds.items.count() == 3 + N


def test_command_errors(lab, clip, tmp_path):
    coco = tmp_path / "bad.json"
    coco.write_text(json.dumps({"images": [{"id": 1, "file_name": "x"}]}), encoding="utf-8")
    base = ["--video", str(clip), "--coco", str(coco)]
    with pytest.raises(CommandError, match="Сессия"):
        call_command("cv_import_coco_video", "--lab-session", "00000000-0000-0000-0000-000000000000",
                     "--dataset-name", "x", *base)
    with pytest.raises(CommandError, match="--coco"):
        call_command("cv_import_coco_video", "--lab-session", str(lab.id), "--dataset-name", "x",
                     "--video", str(clip), "--coco", str(tmp_path / "missing.json"))
    with pytest.raises(CommandError, match="Набор"):
        call_command("cv_import_coco_video", "--lab-session", str(lab.id),
                     "--dataset", "00000000-0000-0000-0000-000000000000", *base)
    with pytest.raises(CommandError, match="номера кадра"):
        call_command("cv_import_coco_video", "--lab-session", str(lab.id), "--dataset-name", "x", *base)
