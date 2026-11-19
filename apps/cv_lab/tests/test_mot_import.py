"""Импорт «видео + разметка MOT»: кадры, рамки, теги, эталон прохода из треков."""
import io
import json
import zipfile

import cv2
import numpy as np
import pytest
from django.core.management import CommandError, call_command

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv_lab.importers.mot_video import import_mot_video, read_mot_text
from apps.cv_lab.models import LabAnnotation, LabCountingGT, LabDataset, LabSession

W, H, N = 64, 48, 10
LINE = "0,24,64,24"  # горизонтальная линия; движение сверху вниз — «in»


@pytest.fixture
def lab(db, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    tenant = TenantFactory()
    sess = LabSession.objects.create(tenant=tenant, name="mot", created_by=UserFactory(tenant=tenant, role="admin"))
    return sess


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "walk.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (W, H))
    for _ in range(N):
        writer.write(np.zeros((H, W, 3), dtype=np.uint8))
    writer.release()
    return path


def _mot_text():
    """Трек 1 идёт сверху вниз через y=24; трек 2 стоит вверху; на кадре 1 — три рамки."""
    rows = [f"{f},1,10,{2 + 4 * (f - 1)},8,8,1,1,1" for f in range(1, N + 1)]
    rows += [f"{f},2,40,2,8,8,1,1,1" for f in range(1, N + 1)]
    rows.append("1,3,50,30,6,6,1,1,1")
    return "\n".join(rows)


def test_import_frames_boxes_tags_and_passage(lab, clip):
    ds = LabDataset.objects.create(lab_session=lab, name="walk")
    result = import_mot_video(dataset=ds, video_path=clip, mot_text=_mot_text(), every_n=2,
                              line=[[0, 24], [64, 24]], tags=["altitude_5m"], dense_threshold=3)
    assert result["items"] == 5 and result["mot_frames"] == N
    first = ds.items.get(frame_index=0)
    assert first.tags == ["altitude_5m", "dense"] and first.annotations.count() == 3
    assert ds.items.get(frame_index=2).tags == ["altitude_5m", "sparse"]
    box = LabAnnotation.objects.filter(item=first).order_by("bbox_json").first().bbox_json
    assert box["abs"] == [10.0, 2.0, 18.0, 10.0] and box["norm"][0] == pytest.approx(10 / W)
    gt = LabCountingGT.objects.get(dataset=ds)
    assert (gt.gt_count_in, gt.gt_count_out, gt.source) == (1, 0, LabCountingGT.Source.REFERENCE)
    assert json.loads(gt.notes)["n_tracks"] == 3
    assert gt.source_video.zone_config == {"line": [[0.0, 24.0], [64.0, 24.0]]}
    assert result["passage"]["reference"]["crossed"] == [{"track_id": 1, "direction": "in"}]
    ds.refresh_from_db()
    assert ds.num_items == 5 and ds.classes_json == [{"id": 0, "name": "sheep"}]


def test_import_without_line(lab, clip):
    ds = LabDataset.objects.create(lab_session=lab, name="walk", classes_json=[{"id": 0, "name": "ewe"}])
    result = import_mot_video(dataset=ds, video_path=clip, mot_text=_mot_text(), max_frames=2)
    assert result["items"] == 2 and result["passage"] is None and result["zone_config"] is None
    assert not LabCountingGT.objects.filter(dataset=ds).exists() and ds.items.first().tags == []


def test_read_mot_text(tmp_path):
    txt = tmp_path / "gt.txt"
    txt.write_text("1,1,0,0,1,1,1,1,1", encoding="utf-8")
    assert read_mot_text(txt).startswith("1,1")
    archive = tmp_path / "mot.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("gt/gt.txt", "2,1,0,0,1,1,1,1,1")
    assert read_mot_text(archive).startswith("2,1")
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("readme.txt", "x")
    with pytest.raises(ValueError):
        read_mot_text(empty)


def test_command(lab, clip, tmp_path):
    mot = tmp_path / "gt.txt"
    mot.write_text(_mot_text(), encoding="utf-8")
    report = tmp_path / "report.json"
    out = io.StringIO()
    call_command("cv_import_mot", "--lab-session", str(lab.id), "--dataset-name", "walk", "--video", str(clip),
                 "--mot", str(mot), "--line", LINE, "--tag", "near", "--report", str(report), stdout=out)
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["passage"]["reference"]["count_in"] == 1 and "in=1" in out.getvalue()
    ds = LabDataset.objects.get(pk=data["dataset"])
    assert ds.source_kind == LabDataset.SourceKind.MOT_VIDEO
    call_command("cv_import_mot", "--lab-session", str(lab.id), "--dataset", str(ds.id), "--video", str(clip),
                 "--mot", str(mot), "--max-frames", "1", stdout=io.StringIO())
    assert ds.items.count() == N + 1


def test_command_errors(lab, clip, tmp_path):
    mot = tmp_path / "gt.txt"
    mot.write_text("bad", encoding="utf-8")
    base = ["cv_import_mot", "--lab-session", str(lab.id), "--video", str(clip), "--mot", str(mot)]
    with pytest.raises(CommandError):
        call_command("cv_import_mot", "--lab-session", "00000000-0000-0000-0000-000000000000",
                     "--dataset-name", "x", "--video", str(clip), "--mot", str(mot))
    with pytest.raises(CommandError):
        call_command(*base[:4], str(tmp_path / "missing.avi"), "--mot", str(mot), "--dataset-name", "x")
    with pytest.raises(CommandError):
        call_command(*base, "--dataset", "00000000-0000-0000-0000-000000000000")
    with pytest.raises(CommandError):
        call_command(*base, "--dataset-name", "x", "--line", "1,2,3")
    with pytest.raises(CommandError):
        call_command(*base, "--dataset-name", "x")  # разметка не разбирается
