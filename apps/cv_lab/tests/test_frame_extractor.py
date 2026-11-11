"""Тест извлечения кадров из UploadedVideo в LabDatasetItem.

Не зависит от реального видео — мокируем iter_video_frames и probe_video.
File.path также мокируем, чтобы Django storage не валидировал расположение.
"""
from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.models import UploadedVideo
from apps.cv_lab.models import LabDataset, LabDatasetItem, LabSession

pytestmark = pytest.mark.django_db


@dataclasses.dataclass
class _FakeMeta:
    fps: float = 25.0
    frame_count: int = 100
    width: int = 64
    height: int = 48
    duration_sec: float = 4.0


def _fake_iter_frames(*args, **kwargs):
    """Возвращает 3 кадра RGB 64x48."""
    for idx in (0, 30, 60):
        yield idx, np.full((48, 64, 3), 128, dtype=np.uint8)


def _make_video(tenant):
    """UploadedVideo с FieldFile, использующим относительный путь.

    Django storage отбрасывает абсолютные пути за пределами MEDIA_ROOT
    через safe_join, поэтому используем относительный путь — он успешно
    разворачивается в `/app/media/cv_uploaded_videos/dummy.mp4` (файл может
    не существовать: probe_video и iter_video_frames в тесте замокированы).
    """
    video = UploadedVideo.objects.create(
        tenant=tenant, original_name="dummy.mp4", size_bytes=16
    )
    video.file.name = "cv_uploaded_videos/dummy.mp4"
    video.save(update_fields=["file"])
    return video


def test_create_dataset_from_video_writes_items(monkeypatch):
    from apps.cv_lab.services import frame_extractor

    monkeypatch.setattr(frame_extractor, "probe_video", lambda path: _FakeMeta())
    monkeypatch.setattr(frame_extractor, "iter_video_frames", _fake_iter_frames)

    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="x", created_by=u)
    ds = LabDataset.objects.create(lab_session=sess, name="from_vid")

    video = _make_video(t)

    res = frame_extractor.create_dataset_from_video(
        dataset=ds, uploaded_video=video, every_n_frames=30, max_frames=10
    )
    assert res["created"] == 3
    assert res["skipped"] == 0
    items = list(LabDatasetItem.objects.filter(dataset=ds).order_by("frame_index"))
    assert len(items) == 3
    assert [it.frame_index for it in items] == [0, 30, 60]
    for it in items:
        assert it.image  # JPEG прицеплен
        assert it.width == 64
        assert it.height == 48


def test_skip_existing_frames(monkeypatch):
    from apps.cv_lab.services import frame_extractor

    monkeypatch.setattr(frame_extractor, "probe_video", lambda path: _FakeMeta())
    monkeypatch.setattr(frame_extractor, "iter_video_frames", _fake_iter_frames)

    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="x", created_by=u)
    ds = LabDataset.objects.create(lab_session=sess, name="from_vid")

    video = _make_video(t)

    # Создадим один item заранее
    LabDatasetItem.objects.create(dataset=ds, frame_index=30, source_video=video, width=64, height=48)

    res = frame_extractor.create_dataset_from_video(
        dataset=ds, uploaded_video=video, every_n_frames=30, max_frames=10
    )
    assert res["created"] == 2
    assert res["skipped"] == 1
