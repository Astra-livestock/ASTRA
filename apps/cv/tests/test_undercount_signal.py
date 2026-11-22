"""
Признак возможного недосчёта: доля слабых кандидатов (ниже рабочего порога)
в сессии и предупреждение проверяющему.
"""
from types import SimpleNamespace
from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import SpeciesFactory
from apps.cv.models import CountingSession
from apps.cv.pipelines import counting
from apps.cv.pipelines.counting import CountingPipeline, Detection

pytestmark = pytest.mark.django_db


def _det(score, x=0):
    return Detection(bbox=(x, 0, x + 10, 10), score=score)


class TestPipelineStats:
    def test_counts_weak_and_counted_candidates(self):
        p = CountingPipeline(detector=None, zone_config={}, min_score=0.25, candidate_score=0.05)
        assert p.candidate_stats()["weak_share"] is None
        p.step(None, 0, detections=[_det(0.9), _det(0.3, 20), _det(0.1, 40), _det(0.01, 60)])
        p.step(None, 1, detections=[_det(0.2), _det(0.06, 20)])
        stats = p.params_snapshot()["candidates"]
        assert stats == {"candidate_score": 0.05, "counted": 2, "weak": 3, "weak_share": 0.6}

    def test_default_candidate_score_from_settings(self, settings):
        settings.CV_CANDIDATE_SCORE = 0.1
        assert CountingPipeline(detector=None, zone_config={}).candidate_score == 0.1


class TestDetectorThreshold:
    def _mv(self, config):
        return SimpleNamespace(is_baseline=False, weights_path="w.onnx", config_json=config, id="m")

    def test_candidate_score_lowers_threshold_on_a_copy(self):
        mv = self._mv({"score_threshold": 0.3, "input_size": 1280})
        seen = {}

        class Fake:
            def __init__(self, model_version):
                seen["config"] = model_version.config_json
                self.backend = object()

        with mock.patch.object(counting, "ModelBackedDetector", Fake):
            counting.get_detector(mv, candidate_score=0.05)
            assert seen["config"] == {"score_threshold": 0.05, "input_size": 1280}
            assert mv.config_json["score_threshold"] == 0.3
            counting.get_detector(self._mv({"score_threshold": 0.01}), candidate_score=0.05)
            assert seen["config"]["score_threshold"] == 0.01
            counting.get_detector(self._mv({}), candidate_score=0.05)
            assert seen["config"]["score_threshold"] == 0.05


def _session(tenant, **kw):
    camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
    return CountingSession.objects.create(tenant=tenant, camera=camera, species=SpeciesFactory(),
                                          status=CountingSession.Status.AWAITING_REVIEW, **kw)


class TestSessionWarning:
    def test_properties(self, settings):
        tenant = TenantFactory()
        settings.CV_UNDERCOUNT_WARN_SHARE = 0.15
        model = CountingSession.DetectorKind.MODEL
        weak = _session(tenant, detector_kind=model, pipeline_params={"candidates": {"weak_share": 0.34}})
        assert weak.possible_undercount and weak.weak_candidate_percent == 34
        ok = _session(tenant, detector_kind=model, pipeline_params={"candidates": {"weak_share": 0.05}})
        assert not ok.possible_undercount
        heuristic = _session(tenant, detector_kind=CountingSession.DetectorKind.HEURISTIC,
                             pipeline_params={"candidates": {"weak_share": 0.9}})
        assert not heuristic.possible_undercount
        old = _session(tenant, detector_kind=model, pipeline_params={})
        assert old.weak_candidate_share is None and old.weak_candidate_percent is None
        assert not old.possible_undercount

    def test_detail_page_and_api(self):
        from rest_framework.test import APIClient

        from apps.accounts.tests.tokens import bearer_token

        tenant = TenantFactory()
        user = UserFactory(tenant=tenant, role="admin")
        cs = _session(tenant, detector_kind=CountingSession.DetectorKind.MODEL,
                      pipeline_params={"candidates": {"weak_share": 0.44}})
        client = Client()
        client.force_login(user)
        html = client.get(reverse("cv:counting_detail", args=[cs.pk])).content.decode()
        assert "Возможен недосчёт" in html and "44 %" in html
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
        data = api.get(f"/api/counting-sessions/{cs.pk}/").json()
        assert (data["weak_candidate_share"], data["possible_undercount"]) == (0.44, True)
        cs.pipeline_params = {"candidates": {"weak_share": 0.02}}
        cs.save(update_fields=["pipeline_params"])
        assert "Возможен недосчёт" not in client.get(reverse("cv:counting_detail", args=[cs.pk])).content.decode()


class TestNoCandidates:
    """Модель не нашла ни одной рамки, даже слабой: ноль не надёжен, проверяющего предупреждают."""

    def test_property(self):
        tenant = TenantFactory()
        model = CountingSession.DetectorKind.MODEL
        empty = {"candidates": {"candidate_score": 0.05, "counted": 0, "weak": 0, "weak_share": None}}
        assert _session(tenant, detector_kind=model, pipeline_params=empty).no_candidates
        seen = {"candidates": {"counted": 0, "weak": 3, "weak_share": 1.0}}
        assert not _session(tenant, detector_kind=model, pipeline_params=seen).no_candidates
        assert not _session(tenant, detector_kind=model, pipeline_params={}).no_candidates
        heuristic = CountingSession.DetectorKind.HEURISTIC
        assert not _session(tenant, detector_kind=heuristic, pipeline_params=empty).no_candidates

    def test_detail_page_and_api(self):
        from rest_framework.test import APIClient

        from apps.accounts.tests.tokens import bearer_token

        tenant = TenantFactory()
        user = UserFactory(tenant=tenant, role="admin")
        cs = _session(tenant, detector_kind=CountingSession.DetectorKind.MODEL,
                      pipeline_params={"candidates": {"counted": 0, "weak": 0, "weak_share": None}})
        client = Client()
        client.force_login(user)
        html = client.get(reverse("cv:counting_detail", args=[cs.pk])).content.decode()
        assert "Модель не нашла ни одного животного" in html
        assert "Возможен недосчёт" not in html
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
        assert api.get(f"/api/counting-sessions/{cs.pk}/").json()["no_candidates"] is True
