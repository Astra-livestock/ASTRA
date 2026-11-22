"""Воспроизводимая оценка: пороги и классы прогона, подсчёт по кадрам, происхождение,
сравнение прогонов, ZIP с материалами, команда cv_evaluate, лучшая эпоха обучения."""
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import Client
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.pipelines.counting import Detection
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.metrics.detection import compute_detection_metrics
from apps.cv_lab.models import (
    LabAnnotation,
    LabCountingGT,
    LabDataset,
    LabDatasetItem,
    LabMetricSnapshot,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
)
from apps.cv_lab.services import evidence, provenance, runner
from apps.cv_lab.training.yolo_trainer import best_epoch_metric

pytestmark = pytest.mark.django_db


def _png():
    buf = io.BytesIO()
    Image.fromarray(np.full((20, 20, 3), 90, dtype=np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return Path(settings.MEDIA_ROOT)


@pytest.fixture
def lab():
    tenant = TenantFactory()
    admin = UserFactory(tenant=tenant, role="admin")
    sess = LabSession.objects.create(tenant=tenant, name="eval", created_by=admin)
    ds = LabDataset.objects.create(lab_session=sess, name="sheep", classes_json=[{"id": 0, "name": "sheep"}])
    items = []
    specs = [(["near"], None, 2), (["dense", "distant"], None, 1), ([], 3, 0), ([], None, 0)]
    for i, (tags, gt_count, n_boxes) in enumerate(specs):
        item = LabDatasetItem(dataset=ds, frame_index=i, width=20, height=20, tags=tags, gt_count=gt_count)
        item.image.save(f"f{i}.png", ContentFile(_png()), save=False)
        item.save()
        for b in range(n_boxes):
            LabAnnotation.objects.create(item=item, class_id=0, bbox_json={"abs": [b * 10, 0, b * 10 + 8, 8]})
        items.append(item)
    return SimpleNamespace(tenant=tenant, admin=admin, sess=sess, ds=ds, items=items)


def _coco_detector():
    """Модель COCO: овца — класс 18, плюс человек (0) с высокой уверенностью."""
    def detect(rgb):
        return [Detection(bbox=(0, 0, 8, 8), score=0.9, class_id=18, class_name="sheep"),
                Detection(bbox=(10, 0, 18, 8), score=0.1, class_id=18, class_name="sheep"),
                Detection(bbox=(2, 2, 6, 6), score=0.95, class_id=0, class_name="person")]
    return SimpleNamespace(detect=detect)


def _run(lab, **params):
    return LabRun.objects.create(lab_session=lab.sess, dataset=lab.ds, model_version=ModelVersionFactory(),
                                 kind=LabRun.Kind.OFFLINE_DATASET, params_json=params)


class TestRunnerEvaluation:
    def test_coco_mapping_thresholds_and_image_counting(self, lab):
        run = _run(lab, keep_classes=[18], class_map={"18": 0}, count_conf=0.5)
        with mock.patch.object(runner, "_load_detector", return_value=_coco_detector()) as load:
            summary = runner.execute_lab_run(run.id)
        assert load.call_args.args[1]["score_threshold"] == runner.DEFAULT_EVAL_CONF  # mAP на низком пороге
        det = LabMetricSnapshot.objects.get(run=run, kind="detection").data_json
        # человек отброшен, овца сопоставлена с классом разметки; P/R — на рабочем пороге 0.5
        assert det["score_threshold"] == 0.5 and det["n_predictions"] == 8 and det["n_predictions_at_threshold"] == 4
        assert det["tp"] == 2 and det["class_policy"]["class_map"] == {"18": 0}
        ic = LabMetricSnapshot.objects.get(run=run, kind="image_counting").data_json
        # набор размечен: кадр 3 без рамок — эталон 0 (животных нет), а не «эталона нет»;
        # кадр 2 — явный эталон 3 при 1 рамке
        assert ic["overall"]["n_images"] == 4
        by_image = {r["image"]: r for r in ic["per_image"]}
        assert [by_image[k]["gt"] for k in sorted(by_image)] == [2, 1, 3, 0]
        assert set(ic["by_tag"]) == {"near", "dense", "distant"}
        assert summary["count_mae"] == pytest.approx((1 + 0 + 2 + 1) / 4)
        # на каждом кадре одна рамка овцы 0,1 — слабый кандидат (от 0,05 до рабочего порога 0,5)
        assert [by_image[k]["weak"] for k in sorted(by_image)] == [1, 1, 1, 1]
        assert ic["overall"]["weak_share"] == pytest.approx(0.5) and ic["overall"]["n_no_candidates"] == 0
        assert summary["count_weak_share"] == pytest.approx(0.5)
        prov = summary["provenance"]
        assert prov["thresholds"] == {"eval_conf": 0.001, "count_conf": 0.5, "iou_for_eval": 0.5}
        assert prov["dataset"]["n_items"] == 4 and prov["dataset"]["n_annotations"] == 3
        assert prov["model"]["weights_sha256"] is None and "software" in prov

    def test_without_class_policy_coco_class_never_matches(self, lab):
        run = _run(lab)
        with mock.patch.object(runner, "_load_detector", return_value=_coco_detector()):
            summary = runner.execute_lab_run(run.id)
        assert summary["tp"] == 0  # без сопоставления класс 18 ≠ 0

    def test_effective_config_and_detector_copy(self, lab):
        run = _run(lab, eval_conf=0.05, nms_iou=0.6, input_size=320)
        cfg = runner.effective_model_config(run)
        assert (cfg["score_threshold"], cfg["conf_threshold"], cfg["nms_iou"], cfg["iou_threshold"],
                cfg["input_size"]) == (0.05, 0.05, 0.6, 0.6, 320)
        assert runner.effective_model_config(run, score=0.3)["score_threshold"] == 0.3
        mv = run.model_version
        original = dict(mv.config_json or {})
        with mock.patch("apps.cv.pipelines.counting.get_detector", side_effect=lambda m: m) as get:
            adapter = runner._load_detector(mv, cfg)
        assert adapter.detector.config_json["score_threshold"] == 0.05
        assert get.call_args.args[0] is not mv and (mv.config_json or {}) == original


class TestDetectionThreshold:
    def test_map_uses_all_predictions_pr_uses_threshold(self):
        gts = {0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0}]}
        preds = {0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.1, "class_id": 0}]}
        low = compute_detection_metrics(preds, gts, [{"id": 0}], score_threshold=0.5)
        assert low["tp"] == 0 and low["fn"] == 1 and low["n_predictions"] == 1
        assert low["map"]["map_50"] == pytest.approx(1.0)


class TestProvenance:
    def test_file_sha256(self, media):
        assert provenance.file_sha256("") is None and provenance.file_sha256("missing.onnx") is None
        (media / "w").mkdir(parents=True)
        (media / "w" / "m.onnx").write_bytes(b"weights")
        rel = provenance.file_sha256("w/m.onnx")
        assert rel == provenance.file_sha256(str(media / "w" / "m.onnx")) and len(rel) == 64

    def test_dataset_fingerprint_tracks_content(self, lab):
        before = provenance.dataset_fingerprint(lab.ds)
        assert before == provenance.dataset_fingerprint(lab.ds)
        LabDatasetItem.objects.filter(pk=lab.items[3].pk).update(tags=["night"])
        assert provenance.dataset_fingerprint(lab.ds)["sha256"] != before["sha256"]

    def test_system_snapshot_failure_does_not_break_run(self, lab):
        run = _run(lab)
        with mock.patch("apps.cv_lab.services.system_info.get_system_snapshot", side_effect=RuntimeError("boom")):
            prov = provenance.run_provenance(run, effective_config={}, class_policy={}, thresholds={})
        assert prov["system"] == {"error": "boom"}

    def test_compact_system_shape(self):
        snap = {"collected_at": "t", "environment": {}, "cpu": {"cpu_count_physical": 4}, "torch": {},
                "gpu": {"available": True, "devices": [{"name": "T4", "memory_total_mb": 15000.0, "x": 1}]}}
        with mock.patch("apps.cv_lab.services.system_info.get_system_snapshot", return_value=snap):
            out = provenance._compact_system()
        assert out["cpu"]["cores_physical"] == 4
        assert out["gpu"]["devices"] == [{"name": "T4", "memory_total_mb": 15000.0}]


def _completed(lab, per_image, **summary):
    run = _run(lab)
    LabRun.objects.filter(pk=run.pk).update(status=LabRun.Status.COMPLETED, summary_json=summary)
    run.refresh_from_db()
    LabMetricSnapshot.objects.create(run=run, kind="image_counting", data_json={
        "per_image": per_image, "by_tag": {"near": {"mae": 1.0, "n_images": 1}}})
    LabMetricSnapshot.objects.create(run=run, kind="technical", data_json={"fps": {}})
    return run


def _rows(*errors):
    return [{"image": f"i{k}", "tags": ["near"], "gt": 5, "pred": 5 + e, "signed_error": e, "abs_error": abs(e)}
            for k, e in enumerate(errors)]


class TestEvidence:
    def test_validation(self, lab):
        with pytest.raises(ValueError):
            evidence.compare_runs([])
        with pytest.raises(ValueError):
            evidence.compare_runs([_run(lab)])
        a = _completed(lab, _rows(1))
        other_ds = LabDataset.objects.create(lab_session=lab.sess, name="other")
        b = _completed(lab, _rows(1))
        LabRun.objects.filter(pk=b.pk).update(dataset=other_ds)
        b.refresh_from_db()
        with pytest.raises(ValueError):
            evidence.compare_runs([a, b])

    def test_compare_and_zip(self, lab):
        a = _completed(lab, _rows(3, 0, 2), count_mae=5 / 3, provenance={"model": {"weights_sha256": "ab"}})
        b = _completed(lab, _rows(1, 0, 4), count_mae=5 / 3)
        cmp = evidence.compare_runs([a, b])
        paired = cmp["paired_vs_baseline"][0]
        assert (paired["b_better"], paired["equal"], paired["b_worse"]) == (1, 1, 1)
        assert cmp["runs"][0]["count_mae"] == pytest.approx(5 / 3) and str(a.id) in cmp["by_tag"]
        zf = zipfile.ZipFile(io.BytesIO(evidence.build_evidence_zip([a, b])))
        names = set(zf.namelist())
        assert {"manifest.json", "summary.csv", "comparison.json", f"runs/{a.id}/per_image.csv",
                f"runs/{a.id}/image_counting.json", f"runs/{b.id}/technical.json"} <= names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["runs"][0]["provenance"]["model"]["weights_sha256"] == "ab"
        assert "i0,near,5,8,3,3" in zf.read(f"runs/{a.id}/per_image.csv").decode()
        single = zipfile.ZipFile(io.BytesIO(evidence.build_evidence_zip([a])))
        assert "comparison.json" not in single.namelist()


class TestCompareEndpoints:
    def _api(self, lab):
        api = APIClient()
        api.force_authenticate(lab.admin)
        return api

    def test_api_compare_and_export(self, lab):
        api = self._api(lab)
        a, b = _completed(lab, _rows(1)), _completed(lab, _rows(0))
        pending = _run(lab)
        url = "/api/cv/lab/runs/"
        assert api.get(url + "compare/", {"runs": "nope"}).status_code == 404
        assert api.get(url + "compare/", {"runs": "00000000-0000-0000-0000-000000000000"}).status_code == 404
        assert api.get(url + "compare/", {"runs": f"{a.id},{pending.id}"}).status_code == 400
        resp = api.get(url + "compare/", {"runs": f"{a.id},{b.id}"})
        assert resp.status_code == 200 and resp.json()["paired_vs_baseline"][0]["b_better"] == 1
        assert api.get(url + "export/", {"runs": str(pending.id)}).status_code == 400
        resp = api.get(url + "export/", {"runs": f"{a.id},{b.id}"})
        assert resp.status_code == 200 and resp["Content-Type"] == "application/zip"
        assert "manifest.json" in zipfile.ZipFile(io.BytesIO(resp.content)).namelist()

    def test_web_compare_page(self, lab):
        client = Client()
        client.force_login(lab.admin)
        a, b = _completed(lab, _rows(1)), _completed(lab, _rows(0))
        assert client.get("/cv/lab/runs/compare/").status_code == 404
        assert client.get("/cv/lab/runs/compare/", {"runs": "x"}).status_code == 404
        page = client.get("/cv/lab/runs/compare/", {"runs": f"{a.id},{b.id}"})
        assert page.status_code == 200 and page.context["tag_rows"][0]["tag"] == "near"
        assert page.context["comparison"]["paired_vs_baseline"][0]["run_name"]
        bad = client.get("/cv/lab/runs/compare/", {"runs": f"{a.id},{_run(lab).id}"})
        assert bad.status_code == 200 and bad.context["error"] and bad.context["tag_rows"] == []
        listing = client.get("/cv/lab/runs/")
        assert listing.status_code == 200 and b"compare-pick" in listing.content

    def test_run_detail_shows_counting_and_provenance(self, lab):
        client = Client()
        client.force_login(lab.admin)
        run = _completed(lab, _rows(1), provenance={"model": {"weights_sha256": "cafe"}, "dataset": None})
        LabMetricSnapshot.objects.filter(run=run, kind="image_counting").update(data_json={
            "overall": {"mae": 1.0, "mape": 20.0, "bias": 1.0, "n_images": 1, "gt_total": 5, "pred_total": 6,
                        "n_zero_gt": 1},
            "by_tag": {"near": {"n_images": 1, "mae": 1.0, "mape": None, "bias": 1.0}}, "count_conf": 0.25})
        page = client.get(f"/cv/lab/runs/{run.id}/")
        assert page.status_code == 200 and b"cafe" in page.content and b"runProvenance" in page.content


class TestCvEvaluateCommand:
    def test_errors(self, lab, tmp_path):
        out = str(tmp_path / "e.zip")
        mv = ModelVersionFactory()
        with pytest.raises(CommandError):
            call_command("cv_evaluate", dataset=str(lab.ds.id), models=[str(mv.id)], params="{", out=out)
        with pytest.raises(CommandError):
            call_command("cv_evaluate", dataset=str(lab.ds.id), models=[str(mv.id)], params="[]", out=out)
        with pytest.raises(CommandError):
            call_command("cv_evaluate", dataset="00000000-0000-0000-0000-000000000000", models=[str(mv.id)], out=out)
        with pytest.raises(CommandError):
            call_command("cv_evaluate", dataset=str(lab.ds.id), models=["00000000-0000-0000-0000-000000000000"],
                         out=out)
        empty = LabDataset.objects.create(lab_session=lab.sess, name="empty")
        with pytest.raises(CommandError):
            call_command("cv_evaluate", dataset=str(empty.id), models=[str(mv.id)], out=out)

    def test_two_models_write_zip(self, lab, tmp_path):
        out = tmp_path / "res" / "e.zip"
        a, b = ModelVersionFactory(), ModelVersionFactory()
        with mock.patch.object(runner, "_load_detector", return_value=_coco_detector()):
            call_command("cv_evaluate", "--dataset", str(lab.ds.id), "--model", str(a.id), "--model", str(b.id),
                         "--params", json.dumps({"keep_classes": [18], "class_map": {"18": 0}}), "--out", str(out),
                         stdout=io.StringIO())
        zf = zipfile.ZipFile(out)
        assert "comparison.json" in zf.namelist()
        runs = LabRun.objects.filter(dataset=lab.ds).order_by("created_at")
        assert runs.count() == 2 and all(r.params_json["seed"] == 0 for r in runs)

    def test_count_only_dataset(self, lab, tmp_path):
        ds = LabDataset.objects.create(lab_session=lab.sess, name="passes", kind=LabDataset.Kind.COUNTING_GT)
        LabCountingGT.objects.create(dataset=ds, gt_count_in=3)
        out = tmp_path / "c.zip"
        call_command("cv_evaluate", dataset=str(ds.id), models=[str(ModelVersionFactory().id)], out=str(out),
                     stdout=io.StringIO())
        run = LabRun.objects.get(dataset=ds)
        assert run.status == LabRun.Status.COMPLETED and out.is_file()


class TestBestEpoch:
    def test_selection(self, lab):
        job = LabTrainingJob.objects.create(lab_session=lab.sess, base_model_version=ModelVersionFactory(),
                                            dataset=lab.ds)
        assert best_epoch_metric(job) is None
        LabTrainingMetric.objects.create(job=job, epoch=1, train_loss=0.9)
        LabTrainingMetric.objects.create(job=job, epoch=2, train_loss=0.8)
        assert best_epoch_metric(job).epoch == 2  # метрик валидации нет — последняя эпоха
        LabTrainingMetric.objects.filter(job=job, epoch=1).update(map_50=0.5, map_50_95=0.3)
        LabTrainingMetric.objects.create(job=job, epoch=3, map_50=0.9, map_50_95=0.1)
        LabTrainingMetric.objects.create(job=job, epoch=4, map_50=0.5, map_50_95=0.3)
        assert best_epoch_metric(job).epoch == 1  # fitness выше у 1 и 4; при равенстве — более ранняя
