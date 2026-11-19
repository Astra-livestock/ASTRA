"""Эталон прохода из треков MOT, ошибка правила зоны и трекера, ветки counting_runner."""
from types import SimpleNamespace
from unittest import mock

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.models import UploadedVideo
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import LabCountingGT, LabDataset, LabRun, LabSession
from apps.cv_lab.services import counting_runner, passage

LINE = {"line": [[50, 100], [50, 0]]}  # правая сторона положительна: слева направо — «in»


def _mot(tracks, frames=50):
    """Треки {id: (x0, dx, y)}: слева направо (dx>0), справа налево (dx<0), рамка 10×10.

    Сдвиг 2 px за кадр даёт IoU соседних рамок ≈ 0,67 — с запасом выше порога трекера.
    """
    rows = []
    for tid, (x0, dx, y) in tracks.items():
        for f in range(1, frames + 1):
            rows.append(f"{f},{tid},{x0 + dx * (f - 1)},{y},10,10,1,1,1.0")
    return "\n".join(rows)


def test_parse_mot_rules():
    text = "# comment\n\n1,1,0,0,10,10,1,1,1\n1,2,0,0,10,10,0,1,1\n2,1,1.5,0,10,10,1,2,1\n3,4,5,5,2,2\n"
    frames = passage.parse_mot(text)
    assert set(frames) == {1, 2, 3}
    assert [o["track_id"] for o in frames[1]] == [1]  # not_ignored = 0 пропущена
    assert frames[2][0]["bbox"] == (2, 0, 12, 10) and frames[3][0]["class_id"] == 1  # без полей — класс 1
    assert passage.parse_mot(text, keep_classes={2}) == {2: [{"track_id": 1, "bbox": (2, 0, 12, 10), "class_id": 2}]}
    with pytest.raises(ValueError):
        passage.parse_mot("1,2,3")


def test_reference_zone_rule_and_tracker_agree_on_clean_tracks():
    frames = passage.parse_mot(_mot({1: (0, 2, 10), 2: (90, -2, 40), 3: (0, 0, 70)}))
    ref = passage.reference_crossings(frames, LINE)
    # трек 3 стоит на месте и линию x=50 не пересекает
    assert (ref["count_in"], ref["count_out"], ref["n_tracks"]) == (1, 1, 3)
    assert ref["crossed"] == [{"track_id": 1, "direction": "in"}, {"track_id": 2, "direction": "out"}]
    assert passage.reference_crossings(frames, LINE, "out_of_pen")["count_out"] == 1
    levels = passage.evaluate_passage_levels(frames, LINE, min_track_length=2, cooldown_frames=3)
    assert levels["zone_rule"]["abs_error_total"] == 0 and levels["tracker_on_gt"]["abs_error_total"] == 0
    assert levels["zone_rule"]["ape_total"] == 0.0


def test_point_on_line_is_ignored_and_errors_reported():
    frames = {1: [{"track_id": 7, "bbox": (45, 0, 55, 10)}]}  # центр ровно на линии
    assert passage.reference_crossings(frames, LINE)["n_tracks"] == 0
    err = passage.passage_error({"count_in": 2, "count_out": 0}, {"count_in": 0, "count_out": 0})
    assert err["ape_total"] is None and err["abs_error_total"] == 2 and err["error_in"] == 2
    assert passage.tracker_on_gt_counts({}, LINE) == {"count_in": 0, "count_out": 0}
    with pytest.raises(ValueError):
        passage.reference_crossings(frames, {"polygon": [[0, 0], [1, 1], [0, 1]]})


def test_evaluate_video_counting_without_frames():
    detector = SimpleNamespace(detect=lambda rgb: [])
    with mock.patch("apps.cv.video_processing.iter_video_frames", return_value=iter([])):
        out = passage.evaluate_video_counting("none.mp4", detector, LINE)
    assert out["n_frames"] == 0 and out["mean_latency_ms"] is None and out["count_in"] == 0


@pytest.fixture
def lab(db, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    tenant = TenantFactory()
    sess = LabSession.objects.create(tenant=tenant, name="p", created_by=UserFactory(tenant=tenant, role="admin"))
    ds = LabDataset.objects.create(lab_session=sess, name="passes", kind=LabDataset.Kind.COUNTING_GT)
    return SimpleNamespace(tenant=tenant, sess=sess, ds=ds)


def _video(lab, name="v.mp4", with_file=True):
    video = UploadedVideo.objects.create(tenant=lab.tenant, original_name=name, size_bytes=1)
    if with_file:
        video.file.name = f"cv_uploaded_videos/{name}"
        video.save(update_fields=["file"])
    return video


def _run(lab, **params):
    return LabRun.objects.create(lab_session=lab.sess, dataset=lab.ds, model_version=ModelVersionFactory(),
                                 kind=LabRun.Kind.OFFLINE_VIDEO, params_json=params)


@pytest.mark.django_db
class TestCountingRunnerBranches:
    def test_operator_gt_excluded_by_default(self, lab):
        LabCountingGT.objects.create(dataset=lab.ds, gt_count_in=3, source=LabCountingGT.Source.OPERATOR)
        out = counting_runner.evaluate_counting_for_run(_run(lab).id)
        assert out == {"available": False, "reason": "no LabCountingGT", "excluded_operator_gt": 1}

    def test_operator_gt_included_on_request_and_model_rerun(self, lab):
        video = _video(lab)
        LabCountingGT.objects.create(dataset=lab.ds, source_video=video, gt_count_in=4,
                                     source=LabCountingGT.Source.OPERATOR)
        run = _run(lab, include_operator_gt=True, zone_config=LINE)
        with mock.patch.object(passage, "evaluate_video_counting",
                               return_value={"count_in": 3, "count_out": 0}) as ev, \
                mock.patch("apps.cv_lab.services.runner._load_detector", return_value="det"):
            agg = counting_runner.evaluate_counting_for_run(run.id)
        assert ev.call_args.args[1] == "det" and ev.call_args.kwargs["direction_mode"] == "into_pen"
        assert agg["per_video"][0]["pred_source"] == "model_rerun" and agg["mape_total"] == 25.0
        assert agg["excluded_operator_gt"] == 0

    def test_no_zone_or_rerun_disabled_falls_back_to_nothing(self, lab):
        LabCountingGT.objects.create(dataset=lab.ds, source_video=_video(lab), gt_count_in=1)
        assert counting_runner.evaluate_counting_for_run(_run(lab).id)["reason"] == "no matched counting sessions"
        assert counting_runner.evaluate_counting_for_run(
            _run(lab, rerun_model=False, zone_config=LINE).id)["reason"] == "no matched counting sessions"

    def test_zero_gt_has_no_mape(self, lab):
        LabCountingGT.objects.create(dataset=lab.ds, source_video=_video(lab), gt_count_in=0)
        with mock.patch.object(passage, "evaluate_video_counting", return_value={"count_in": 0, "count_out": 0}), \
                mock.patch("apps.cv_lab.services.runner._load_detector", return_value="det"):
            agg = counting_runner.evaluate_counting_for_run(_run(lab, zone_config=LINE).id)
        assert agg["available"] and agg["mape_total"] is None

    def test_video_path_variants(self, lab):
        no_file = LabCountingGT(source_video=_video(lab, "a.mp4", with_file=False))
        assert counting_runner._video_path(no_file) is None
        assert counting_runner._video_path(LabCountingGT(source_video=None)) is None
        remote = LabCountingGT(source_video=_video(lab, "b.mp4"))
        with mock.patch("django.core.files.storage.FileSystemStorage.path", side_effect=NotImplementedError):
            assert counting_runner._video_path(remote) is None
        assert counting_runner._video_path(LabCountingGT(source_video=_video(lab, "c.mp4"))).endswith("c.mp4")

    def test_zone_and_direction_from_counting_session(self, lab):
        from apps.cameras.tests.factories import CameraDeviceFactory
        from apps.core.tests.factories import SpeciesFactory
        from apps.cv.models import CountingSession

        cs = CountingSession.objects.create(tenant=lab.tenant, camera=CameraDeviceFactory(tenant=lab.tenant),
                                            species=SpeciesFactory(), zone_config=LINE,
                                            direction=CountingSession.Direction.OUT_OF_PEN)
        LabCountingGT.objects.create(dataset=lab.ds, source_video=_video(lab), counting_session=cs, gt_count_out=2)
        with mock.patch.object(passage, "evaluate_video_counting", return_value={"count_in": 0, "count_out": 2}) as ev, \
                mock.patch("apps.cv_lab.services.runner._load_detector", return_value="det"):
            agg = counting_runner.evaluate_counting_for_run(_run(lab).id)
        assert ev.call_args.args[2] == LINE and ev.call_args.kwargs["direction_mode"] == "out_of_pen"
        assert agg["mae_total"] == 0
