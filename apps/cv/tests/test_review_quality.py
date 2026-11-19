"""Качество проверки подсчётов: исходы, ожидание, величина правки, причины, сверка, CSV."""
from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.cv import services
from apps.cv.models import CountingCorrection, CountingSession, ModelVersion
from apps.cv.review_metrics import _percentile, review_quality, session_review_rows, summarize

pytestmark = pytest.mark.django_db


@pytest.fixture
def farm():
    tenant = TenantFactory()
    operator = UserFactory(tenant=tenant, role="operator")
    zootech = UserFactory(tenant=tenant, role="zootech")
    group = HousingGroupFactory(tenant=tenant)
    for _ in range(5):
        AnimalFactory(tenant=tenant, species=group.species, current_group=group)
    camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
    model = ModelVersion.objects.create(name="yolo11n", version="1", task="counting", framework="onnx")
    return tenant, operator, zootech, group, camera, model


def _awaiting(farm, raw_in, *, minutes_ago=60, model=True, kind=CountingSession.DetectorKind.MODEL, group=True):
    tenant, operator, _, grp, camera, mv = farm
    return CountingSession.objects.create(
        tenant=tenant, camera=camera, species=grp.species, operator=operator, target_group=grp if group else None,
        status=CountingSession.Status.AWAITING_REVIEW, raw_count_in=raw_in, raw_count_out=0,
        review_requested_at=timezone.now() - timedelta(minutes=minutes_ago), detector_kind=kind,
        model_version=mv if model else None)


def _scenario(farm):
    _, operator, zootech, *_ = farm
    a = _awaiting(farm, 5)
    services.confirm_counting_session(counting_session=a, user=zootech)  # совпало с учётом (5)
    b = _awaiting(farm, 3, minutes_ago=30)
    services.apply_counting_correction(counting_session=b, after_in=5, after_out=0,
                                       reason=CountingCorrection.Reason.MISSED, user=zootech)
    c = _awaiting(farm, 9, kind=CountingSession.DetectorKind.HEURISTIC, model=False, group=False)
    services.reject_counting_session(counting_session=c, user=operator, note="туман")
    _awaiting(farm, 4, minutes_ago=5000)  # ждёт, вне 3 дней
    CountingSession.objects.create(tenant=farm[0], camera=farm[4], species=farm[3].species)  # черновик — не входит
    return a, b, c


def test_rows_and_summary(farm):
    a, b, c = _scenario(farm)
    rows = {r["session"]: r for r in session_review_rows(farm[0])}
    assert len(rows) == 4
    assert rows[str(a.id)]["outcome"] == "confirmed_unchanged" and rows[str(a.id)]["correction_abs"] == 0
    assert rows[str(a.id)]["reconciliation"] == "matched" and rows[str(a.id)]["discrepancy"] == 0
    assert rows[str(b.id)]["correction_abs"] == 2 and rows[str(b.id)]["reasons"] == ["missed"]
    assert rows[str(c.id)]["outcome"] == "rejected" and rows[str(c.id)]["reviewer_is_operator"]
    assert rows[str(c.id)]["model"] == "" and rows[str(c.id)]["final_in"] is None
    s = summarize(list(rows.values()))
    assert s["n_sessions"] == 4 and s["n_decided"] == 3 and s["outcomes"]["pending"] == 1
    assert s["share_corrected"] == pytest.approx(1 / 3) and s["correction_mean_abs"] == 1.0
    assert s["reasons"] == {"missed": 1} and s["n_reconciled"] == 2 and s["share_discrepancy"] == 0
    assert s["self_reviewed"] == 1 and s["wait_median_s"] is not None


def test_grouping_and_period(farm):
    _scenario(farm)
    data = review_quality(farm[0], since=timezone.now() - timedelta(days=3))
    assert data["overall"]["n_sessions"] == 3
    assert set(data["by_model"]) == {"yolo11n 1", "—"} and set(data["by_detector_kind"]) == {"model", "heuristic"}
    empty = summarize([])
    assert empty["share_corrected"] is None and empty["wait_median_s"] is None and empty["wait_p90_s"] is None


def test_percentile():
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5 and _percentile([7.0], 0.9) == 7.0


def test_page_and_csv(farm):
    _scenario(farm)
    client = Client()
    client.force_login(farm[2])
    url = reverse("cv:review_quality")
    page = client.get(url)
    assert page.status_code == 200 and page.context["days"] == 90
    assert page.context["reason_rows"][0][1] == 1 and len(page.context["outcome_rows"]) == 4
    assert client.get(url, {"days": "abc"}).context["days"] == 90
    assert client.get(url, {"days": "5"}).context["days"] == 90
    assert client.get(url, {"days": "0"}).context["data"]["overall"]["n_sessions"] == 4
    csv_resp = client.get(url, {"format": "csv", "days": "0"})
    body = csv_resp.content.decode("utf-8-sig")
    assert csv_resp["Content-Type"].startswith("text/csv") and body.startswith("session,requested_at")
    assert len(body.strip().splitlines()) == 5 and ",missed," in body


def test_page_empty_tenant_data():
    tenant = TenantFactory()
    client = Client()
    client.force_login(UserFactory(tenant=tenant, role="admin"))
    page = client.get(reverse("cv:review_quality"))
    assert page.status_code == 200 and page.context["outcome_rows"] == []
