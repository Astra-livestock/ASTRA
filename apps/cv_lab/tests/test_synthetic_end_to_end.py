"""Синтетическое видео с точным эталоном: подсчёт → проверка → сверка и оценка в лаборатории.

Видео и эталон пересечений строит scripts/generate_sample_video.py из одних и
тех же координат, поэтому эталон точен по построению и не зависит от детектора.
"""
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.cv import services
from apps.cv.models import CountingCorrection, CountingSession, HeadcountReconciliation, ModelVersion, UploadedVideo
from apps.cv.pipelines.counting import HeuristicDetector
from apps.cv_lab.models import LabCountingGT, LabDataset, LabRun, LabSession
from apps.cv_lab.services.counting_runner import evaluate_counting_for_run
from apps.cv_lab.services.passage import evaluate_video_counting

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "generate_sample_video.py"


def _generator():
    spec = importlib.util.spec_from_file_location("generate_sample_video", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("synthetic")
    gen = _generator()
    videos = {}
    for scenario in ("gate_entry", "gate_exit"):
        out = out_dir / f"{scenario}.mp4"
        assert gen.main(["--out", str(out), "--scenario", scenario, "--seconds", "10",
                         "--width", "640", "--height", "360", "--fps", "15"]) == 0
        gt = json.loads((out_dir / f"{scenario}.mp4.gt.json").read_text(encoding="utf-8"))
        videos[scenario] = (out, gt)
    return videos


def test_ground_truth_is_consistent(synthetic):
    _, entry = synthetic["gate_entry"]
    _, exit_ = synthetic["gate_exit"]
    assert (entry["count_in"], entry["count_out"]) == (4, 0)
    assert (exit_["count_in"], exit_["count_out"]) == (0, 4)
    assert len(entry["crossings"]) == 4 and entry["zone_config"]["line"] == [[320, 360], [320, 0]]
    assert _generator().ground_truth(10, 15, 640, 360, 3, "pen_dwell")["count_in"] == 0


@pytest.mark.parametrize("scenario", ["gate_entry", "gate_exit"])
def test_pipeline_matches_ground_truth(synthetic, scenario):
    path, gt = synthetic[scenario]
    result = evaluate_video_counting(str(path), HeuristicDetector(), gt["zone_config"], direction_mode="into_pen")
    assert (result["count_in"], result["count_out"]) == (gt["count_in"], gt["count_out"])
    assert result["n_frames"] == gt["frames"] and result["params"]["detector"] == "heuristic"


@pytest.mark.django_db
def test_video_count_review_and_reconciliation(synthetic, settings, tmp_path):
    """Видео → предварительный подсчёт → подтверждение → сверка с группой (совпало)."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    path, gt = synthetic["gate_entry"]
    tenant = TenantFactory()
    zootech = UserFactory(tenant=tenant, role="zootech")
    group = HousingGroupFactory(tenant=tenant)
    for _ in range(gt["count_in"]):
        AnimalFactory(tenant=tenant, species=group.species, current_group=group)
    CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)

    dest = Path(settings.MEDIA_ROOT) / "cv_uploaded_videos" / "gate_entry.mp4"
    dest.parent.mkdir(parents=True)
    shutil.copy(path, dest)
    uv = UploadedVideo.objects.create(tenant=tenant, original_name="gate_entry.mp4", size_bytes=dest.stat().st_size,
                                      zone_config=gt["zone_config"], target_group=group,
                                      # Каждый кадр: тест проверяет проверку и сверку, а при шаге 3 одно из
                                      # синтетических животных пересекает линию раньше трёх наблюдений трека.
                                      frame_skip=1)
    uv.file.name = "cv_uploaded_videos/gate_entry.mp4"
    uv.save(update_fields=["file"])

    uv = services.process_uploaded_video(uploaded_video_id=uv.id, save_difficult_frames=False)
    assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
    session = uv.counting_session
    assert session.status == CountingSession.Status.AWAITING_REVIEW
    assert (session.raw_count_in, session.raw_count_out) == (gt["count_in"], gt["count_out"])
    assert session.confirmed_count_in is None  # до проверки учётного значения нет

    # Детектор эвристический (демонстрация): подтвердить его число без изменений нельзя,
    # учётным становится только число, которое проверяющий ввёл сам по видео.
    with pytest.raises(ValueError):
        services.confirm_counting_session(counting_session=session, user=zootech)
    services.apply_counting_correction(counting_session=session, after_in=gt["count_in"],
                                       after_out=gt["count_out"], reason=CountingCorrection.Reason.OTHER,
                                       note="Пересчитано по видео", user=zootech)
    session.refresh_from_db()
    assert session.is_confirmed and session.confirmed_net == gt["count_in"]
    recon = HeadcountReconciliation.objects.get(session=session)
    assert recon.status == HeadcountReconciliation.Status.MATCHED
    assert (recon.observed_count, recon.expected_count, recon.discrepancy) == (4, 4, 0)


@pytest.mark.django_db
def test_lab_rerun_on_synthetic_video(synthetic, settings, tmp_path):
    """Лаборатория прогоняет модель по видео заново и сравнивает с синтетическим эталоном."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    path, gt = synthetic["gate_exit"]
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="admin")
    dest = Path(settings.MEDIA_ROOT) / "cv_uploaded_videos" / "gate_exit.mp4"
    dest.parent.mkdir(parents=True)
    shutil.copy(path, dest)
    video = UploadedVideo.objects.create(tenant=tenant, original_name="gate_exit.mp4", size_bytes=1)
    video.file.name = "cv_uploaded_videos/gate_exit.mp4"
    video.save(update_fields=["file"])
    sess = LabSession.objects.create(tenant=tenant, name="synthetic", created_by=user)
    ds = LabDataset.objects.create(lab_session=sess, name="passes", kind=LabDataset.Kind.COUNTING_GT)
    LabCountingGT.objects.create(dataset=ds, source_video=video, gt_count_in=gt["count_in"],
                                 gt_count_out=gt["count_out"], gt_total=gt["count_in"] + gt["count_out"],
                                 source=LabCountingGT.Source.SYNTHETIC)
    mv = ModelVersion.objects.create(name="heuristic", version="1", task="counting", framework="heuristic",
                                     is_baseline=True)
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_VIDEO,
                                params_json={"zone_config": gt["zone_config"], "direction_mode": "into_pen"})
    agg = evaluate_counting_for_run(run.id)
    assert agg["available"] and agg["mae_total"] == 0 and agg["mape_total"] == 0
    row = agg["per_video"][0]
    assert row["pred_source"] == "model_rerun" and row["gt_source"] == "synthetic"
    assert (row["pred_count_in"], row["pred_count_out"]) == (0, 4)
    assert not CountingSession.objects.filter(tenant=tenant).exists()  # рабочие сессии не создаются
