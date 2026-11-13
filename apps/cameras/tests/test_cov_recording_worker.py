"""
Фоновая запись (GenericRecordingWorker) и базовый адаптер: писатели RGB/глубины,
деградация режимов, ошибки захвата и записи, итоговый статус. Цикл записи
вызывается синхронно — без потоков и ожидания.
"""
import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import _recording as rec
from apps.cameras.adapters.base import BaseCameraAdapter, CameraError, Frame, NotSupportedError
from apps.cameras.adapters.mock import MockCameraAdapter
from apps.cameras.adapters.opencv_webcam import OpenCVCameraAdapter

RGB = np.full((8, 10, 3), 120, dtype=np.uint8)
DEPTH = np.full((8, 10), 1.5, dtype=np.float32)


class Scripted:
    """Адаптер, который отдаёт заранее заданные кадры или исключения."""

    def __init__(self, rgb=(), depth=(), sync=()):
        self.queues = {"rgb": list(rgb), "depth": list(depth), "sync": list(sync)}

    def _next(self, name):
        q = self.queues[name]
        item = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(item, Exception):
            raise item
        return item

    def capture_rgb(self):
        return self._next("rgb")

    def capture_depth(self):
        return self._next("depth")

    def capture_synchronized(self):
        return self._next("sync")


def run(adapter, tmp_path, **kw):
    worker = rec.GenericRecordingWorker(adapter, storage_root=str(tmp_path / "rec"), fps=1000, **kw)
    with mock.patch.object(rec.time, "sleep"):
        worker._run()
    return worker._finalize()


class TestWorker:
    def test_rgb_video_completed(self, tmp_path):
        result = run(Scripted(rgb=[Frame(rgb=RGB)]), tmp_path, frames_max=3)
        assert result.status == "completed" and result.rgb_frames_count == 4
        assert (tmp_path / "rec" / "manifest.json").exists()

    def test_png_fallback_and_depth(self, tmp_path):
        with mock.patch.dict(sys.modules, {"cv2": None}):
            result = run(Scripted(sync=[Frame(rgb=RGB, depth=DEPTH)], rgb=[Frame(rgb=RGB)]), tmp_path,
                         kind="rgb_plus_depth", frames_max=2)
        assert result.backend == "png-sequence" and result.depth_frames_count == 2
        assert sorted(p.name for p in (tmp_path / "rec" / "depth_frames").glob("*.npy")) == [
            "000000.npy", "000001.npy"]

    def test_rgb_warmup_failure_degrades_to_depth(self, tmp_path):
        adapter = Scripted(rgb=[Frame()], depth=[Frame(depth=DEPTH.astype(np.uint16))])
        result = run(adapter, tmp_path, kind="rgb_plus_depth", frames_max=1)
        assert result.status == "partial" and "degraded to depth_video" in result.partial_errors[0]

    def test_rgb_warmup_failure_fails_rgb_video(self, tmp_path):
        result = run(Scripted(rgb=[CameraError("unplugged")]), tmp_path)
        assert result.status == "failed" and "unplugged" in result.error

    def test_capture_and_write_errors(self, tmp_path):
        adapter = Scripted(rgb=[Frame(rgb=RGB), CameraError("glitch"), Frame(rgb=RGB)])
        worker = rec.GenericRecordingWorker(adapter, storage_root=str(tmp_path / "r"), fps=1000, frames_max=2)
        with mock.patch.object(rec.time, "sleep"), \
                mock.patch.object(rec._OpenCvMp4Writer, "write", side_effect=[None, OSError("disk")]):
            worker._run()
        result = worker._finalize()
        assert result.status == "partial"
        assert any("capture failed" in e for e in result.partial_errors)
        assert any("write failed" in e for e in result.partial_errors)

    def test_too_many_capture_failures(self, tmp_path):
        result = run(Scripted(depth=[CameraError("x")]), tmp_path, kind="depth_video")
        assert result.status == "failed" and result.error.startswith("too many")

    def test_no_frames_and_close_errors(self, tmp_path):
        worker = rec.GenericRecordingWorker(Scripted(), storage_root=str(tmp_path / "r"), kind="depth_video",
                                            duration_max_sec=0.000001)
        worker._rgb_writer = mock.Mock(close=mock.Mock(side_effect=OSError("rgb")), target_path="x.mp4",
                                       is_video_file=lambda: False, backend_name="png-sequence")
        worker._depth_writer = mock.Mock(close=mock.Mock(side_effect=OSError("depth")), target_dir=tmp_path,
                                         frames_written=0)
        with mock.patch.object(rec.GenericRecordingWorker, "_write_manifest", side_effect=None):
            result = worker._finalize()
        assert result.status == "failed"
        assert {"rgb writer close: rgb", "depth writer close: depth"} <= set(result.partial_errors)

    def test_manifest_write_error_is_logged(self, tmp_path):
        worker = rec.GenericRecordingWorker(Scripted(), storage_root=str(tmp_path / "r"))
        with mock.patch("builtins.open", side_effect=OSError("ro fs")):
            worker._write_manifest(status="running")

    def test_lifecycle_and_validation(self, tmp_path):
        with pytest.raises(ValueError):
            rec.GenericRecordingWorker(Scripted(), storage_root=str(tmp_path), kind="thermal")
        worker = rec.GenericRecordingWorker(Scripted(rgb=[Frame(rgb=RGB)]), storage_root=str(tmp_path / "r"),
                                            frames_max=1)
        worker.start()
        with pytest.raises(RuntimeError):
            worker.start()
        result = worker.stop()
        assert not worker.is_running() and result.recording_id == worker.recording_id


class TestWriters:
    def test_mp4_resize_none_and_codec_failure(self, tmp_path):
        writer = rec._OpenCvMp4Writer(str(tmp_path / "a.mp4"), 5, 10, 8)
        writer.write(None)
        writer.write(np.zeros((4, 4, 3), dtype=np.uint8))
        writer.close()
        assert writer.frames_written == 1 and writer.is_video_file()
        import cv2

        closed = mock.Mock(isOpened=mock.Mock(return_value=False))
        with mock.patch.object(cv2, "VideoWriter", return_value=closed) as vw, pytest.raises(RuntimeError):
            vw.fourcc = lambda *a: 0
            rec._OpenCvMp4Writer(str(tmp_path / "b.mp4"), 5, 10, 8)

    def test_png_sequence(self, tmp_path):
        writer = rec._PngSequenceWriter(str(tmp_path / "frames"), 5, 10, 8)
        writer.write(None)
        writer.write(np.zeros((4, 4, 2), dtype=np.uint8))
        writer.write(RGB)
        assert writer.frames_written == 1 and not writer.is_video_file()

    def test_base_writer(self, tmp_path):
        writer = rec._BaseRgbWriter(str(tmp_path / "x"), 5, 10, 8)
        with pytest.raises(NotImplementedError):
            writer.write(RGB)
        writer.close()
        assert writer.is_video_file()

    def test_depth_writer_skips_none(self, tmp_path):
        writer = rec._DepthSequenceWriter(str(tmp_path / "d"))
        writer.write(None)
        assert writer.frames_written == 0


class Minimal(BaseCameraAdapter):
    KIND = "minimal"

    @classmethod
    def list_devices(cls):
        return []

    def open_camera(self):
        self._is_open = True

    def close_camera(self):
        self._is_open = False

    def capture_rgb(self):
        return Frame(rgb=RGB, metadata={"a": 1})


class TestBaseAdapter:
    def test_defaults(self):
        cam = Minimal(serial="s1")
        assert Minimal.is_sdk_available()
        assert cam.start_preview() is None and cam.stop_preview() is None
        assert cam.get_stream_frame().rgb is RGB
        for method in (cam.capture_depth, cam.capture_point_map, cam.capture_point_cloud_raw):
            with pytest.raises(NotSupportedError):
                method()
        assert "serial='s1'" in repr(cam)

    def test_synchronized_collects_supported_parts(self):
        cam = Minimal()
        cam.open_camera()
        frame = cam.capture_synchronized()
        assert frame.rgb is RGB and frame.depth is None and frame.metadata["a"] == 1
        with mock.patch.object(Minimal, "capture_rgb", side_effect=NotSupportedError("no")):
            assert cam.capture_synchronized().rgb is None
        mock_cam = MockCameraAdapter()
        mock_cam.open_camera()
        full = mock_cam.capture_synchronized()
        assert full.depth is not None and full.point_cloud is not None

    def test_recording_requires_root_and_unknown_id(self, tmp_path):
        cam = Minimal()
        with pytest.raises(ValueError):
            cam.start_recording(fps=5, params={})
        with pytest.raises(CameraError):
            cam.stop_recording("nope")

    def test_rgb_only_camera_degrades_depth_recording(self, tmp_path):
        cam = OpenCVCameraAdapter()
        with mock.patch.object(rec.GenericRecordingWorker, "start"):
            info = cam.start_recording(fps=5, params={"storage_root": str(tmp_path), "kind": "rgb_plus_depth"})
        assert info["kind"] == "rgb_video"
        worker = cam._recordings[info["recording_id"]]
        worker._thread = SimpleNamespace(is_alive=lambda: True)
        assert cam.list_active_recordings() == [info["recording_id"]]
