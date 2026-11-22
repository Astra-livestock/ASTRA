"""apps.cv.video_processing на настоящем коротком видео (OpenCV пишет его в tmp)."""
import csv
import sys
import types
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cv import video_processing as vp
from apps.cv.pipelines.counting import Detection

cv2 = pytest.importorskip("cv2")


@pytest.fixture
def video(tmp_path):
    """10 кадров 64×48, 10 fps, MJPG в .avi — кодек есть в любой сборке OpenCV."""
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (64, 48))
    for i in range(10):
        frame = np.full((48, 64, 3), i * 20, dtype=np.uint8)
        writer.write(frame)
    writer.release()
    return path


def test_progress_roundtrip_and_cache_errors():
    vp.report_progress("v1", pct=150, stage="infer", extra={"frames": 3})
    assert vp.read_progress("v1")["pct"] == 100
    with mock.patch.object(vp.cache, "set", side_effect=RuntimeError("redis down")):
        vp.report_progress("v1", pct=10, stage="x")
    with mock.patch.object(vp.cache, "get", side_effect=RuntimeError("redis down")):
        assert vp.read_progress("v1") is None


def test_probe_and_iterate(video):
    meta = vp.probe_video(str(video))
    assert (meta.width, meta.height, meta.frame_count) == (64, 48, 10)
    assert meta.duration_sec == pytest.approx(1.0)
    frames = list(vp.iter_video_frames(str(video), frame_skip=3))
    assert [i for i, _ in frames] == [0, 3, 6, 9]
    assert frames[0][1].shape == (48, 64, 3)
    assert len(list(vp.iter_video_frames(str(video), max_frames=2))) == 2


def test_unreadable_video(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(RuntimeError):
        vp.probe_video(str(bad))
    with pytest.raises(RuntimeError), vp.open_video(str(bad)):
        pass
    with pytest.raises(RuntimeError):
        vp.render_overlay_video(source_path=str(bad), target_path=str(tmp_path / "o.avi"),
                                detections_per_frame={}, zone_config=None)


def test_sha_and_mime(video):
    assert len(vp.compute_sha256(str(video), chunk_size=16)) == 64
    with mock.patch.dict(sys.modules, {"magic": None}):
        assert vp.detect_mime_type(str(video)) == ""
    fake = types.SimpleNamespace(from_file=mock.Mock(side_effect=OSError("libmagic")))
    with mock.patch.dict(sys.modules, {"magic": fake}):
        assert vp.detect_mime_type(str(video)) == ""
    ok = types.SimpleNamespace(from_file=lambda p, mime: "video/x-msvideo")
    with mock.patch.dict(sys.modules, {"magic": ok}):
        assert vp.detect_mime_type(str(video)) == "video/x-msvideo"


class TestValidate:
    def test_accepts_video(self, video, settings):
        settings.CV_VIDEO_ALLOWED_FORMATS = ["avi"]
        with mock.patch.object(vp, "detect_mime_type", return_value="video/x-msvideo"):
            mime, sha = vp.validate_video_file(path=str(video), declared_name="clip.avi")
        assert mime == "video/x-msvideo" and len(sha) == 64

    def test_rejections(self, video, tmp_path, settings):
        settings.CV_VIDEO_ALLOWED_FORMATS = ["avi"]
        settings.CV_VIDEO_MAX_SIZE_MB = 1
        with pytest.raises(ValueError):
            vp.validate_video_file(path=str(tmp_path / "none.avi"), declared_name="none.avi")
        with pytest.raises(ValueError):
            vp.validate_video_file(path=str(video), declared_name="clip.avi", size_bytes=0)
        with pytest.raises(ValueError):
            vp.validate_video_file(path=str(video), declared_name="clip.avi", size_bytes=5 * 1024 * 1024)
        with pytest.raises(ValueError):
            vp.validate_video_file(path=str(video), declared_name="clip.exe")
        with mock.patch.object(vp, "detect_mime_type", return_value="text/html"), pytest.raises(ValueError):
            vp.validate_video_file(path=str(video), declared_name="clip.avi")


def test_write_events_csv(tmp_path):
    ev = SimpleNamespace(occurred_at=datetime(2026, 1, 1, tzinfo=UTC), track_id="t-1", direction="in",
                         confidence=0.912, bbox_json={"bbox": [1, 2, 3, 4]}, frame_capture_id=None,
                         frame_index=7, video_time_sec=0.7)
    ev2 = SimpleNamespace(occurred_at=None, track_id="t-2", direction="out", confidence=0.5,
                          bbox_json=None, frame_capture_id="cap-1", frame_index=None, video_time_sec=None)
    qs = SimpleNamespace(iterator=lambda: iter([ev, ev2]))
    out = tmp_path / "e.csv"
    vp.write_events_csv(qs, str(out))
    rows = list(csv.reader(out.open(encoding="utf-8-sig"), delimiter=";"))
    assert rows[1][:4] == ["2026-01-01T00:00:00+00:00", "t-1", "in", "0.912"]
    assert rows[1][-2:] == ["7", "0.700"]
    assert rows[2][-3:] == ["cap-1", "", ""]


class TestOverlayVideo:
    def test_line_polygon_and_boxes(self, video, tmp_path):
        target = tmp_path / "overlay.avi"
        vp.render_overlay_video(
            source_path=str(video), target_path=str(target),
            detections_per_frame={0: [Detection(bbox=(5, 5, 20, 20), score=0.9)]},
            zone_config={"line": [[0, 24], [63, 24]], "polygon": [[1, 1], [30, 1], [30, 30]]},
            target_fps=10)
        assert target.exists() and target.stat().st_size > 0

    def test_no_codec(self, video, tmp_path):
        closed = mock.Mock(isOpened=mock.Mock(return_value=False))
        with mock.patch.object(cv2, "VideoWriter", return_value=closed) as vw:
            vw.fourcc = lambda *a: 0
            with pytest.raises(RuntimeError):
                vp.render_overlay_video(source_path=str(video), target_path=str(tmp_path / "x.avi"),
                                        detections_per_frame={}, zone_config={})


def _track(tid, bbox, history):
    return SimpleNamespace(track_id=tid, bbox=bbox, centroid_history=history)


class TestLiveOverlay:
    rgb = np.zeros((120, 200, 3), dtype=np.uint8)

    def test_invalid_input(self):
        assert vp.render_live_overlay_bgr(rgb=None, detections=[]) is None
        assert vp.render_live_overlay_bgr(rgb=np.zeros((5, 5)), detections=[]) is None

    @pytest.mark.parametrize("zone", [
        SimpleNamespace(configured=True, kind="line", line=((0, 60), (199, 60))),
        SimpleNamespace(configured=True, kind="polygon", polygon=[(10, 10), (100, 10), (100, 100)]),
        SimpleNamespace(configured=True, kind="gate", line=((0, 40), (199, 40)), line_b=None),
        SimpleNamespace(configured=False),
    ])
    def test_zones_tracks_and_hud(self, zone):
        det_tracked = Detection(bbox=(10, 20, 50, 80), score=0.8)
        det_free = Detection(bbox=(60, 20, 90, 80), score=0.4)
        tracker = SimpleNamespace(active_tracks=[
            _track("track-3", (10, 20, 50, 80), [(30, 50), (32, 52), (35, 55)]),
            _track("abc", (1, 1, 2, 2), [(1, 1), (2, 2)]),
            _track("solo", (3, 3, 4, 4), [(3, 3)]),
        ])
        bgr = vp.render_live_overlay_bgr(
            rgb=self.rgb, detections=[det_tracked, det_free], tracker=tracker, zone_evaluator=zone,
            counts={"in": 2, "out": 1}, frame_index=5, total_frames=10, fps_now=12.5, extra_text="demo")
        assert bgr.shape == (120, 200, 3)

    def test_broken_tracker_and_no_total(self):
        broken = SimpleNamespace()  # нет active_tracks — ошибка подавляется
        bgr = vp.render_live_overlay_bgr(rgb=self.rgb, detections=None, tracker=broken)
        assert bgr is not None


def test_live_preview_write(tmp_path):
    bgr = np.zeros((10, 10, 3), dtype=np.uint8)
    media = tmp_path / "файлы проекта"  # путь с кириллицей: cv2.imwrite на Windows его не открывал
    rel = vp.write_live_preview_atomic(media, "vid", bgr)
    assert rel == vp.live_preview_url_relative("vid")
    assert (media / rel).read_bytes()[:2] == bytes([0xFF, 0xD8])  # JPEG
    with mock.patch.object(cv2, "imencode", return_value=(False, None)):
        assert vp.write_live_preview_atomic(tmp_path, "vid", bgr) is None
    with mock.patch.object(cv2, "imencode", side_effect=OSError("disk full")):
        assert vp.write_live_preview_atomic(tmp_path, "vid", bgr) is None


def test_difficult_frame_preview(tmp_path):
    rgb = np.zeros((20, 20, 3), dtype=np.uint8)
    target = tmp_path / "df" / "a.png"
    vp.save_difficult_frame_preview(rgb=rgb, target_path=str(target),
                                    detections=[Detection(bbox=(1, 1, 10, 10), score=0.5)])
    vp.save_difficult_frame_preview(rgb=rgb, target_path=str(tmp_path / "b.png"))
    assert target.exists()
