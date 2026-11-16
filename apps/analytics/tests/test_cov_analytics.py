"""
Аналитика, оставшиеся ветки: рендер PDF (WeasyPrint подменён), ошибки
задач и постановки в очередь, привес по группам на дашборде здоровья,
страницы и API без привязки к хозяйству.
"""
import sys
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.test import Client
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.analytics import pdf_export, tasks
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.tests.factories import WeighingRecordFactory

pytestmark = pytest.mark.django_db

FAKE_WEASYPRINT = SimpleNamespace(HTML=lambda string: SimpleNamespace(write_pdf=lambda: b"%PDF " + string[:20].encode()))


def web(user):
    client = Client()
    client.force_login(user)
    return client


class TestRender:
    def test_card_and_herd_report(self):
        animal = AnimalFactory()
        WeighingRecordFactory(animal=animal)
        with mock.patch.dict(sys.modules, {"weasyprint": FAKE_WEASYPRINT}):
            assert pdf_export.generate_animal_card_pdf(animal).startswith(b"%PDF")
            assert pdf_export.generate_herd_report_pdf(animal.tenant, species=animal.species).startswith(b"%PDF")

    def test_missing_weasyprint(self):
        with mock.patch.dict(sys.modules, {"weasyprint": None}), pytest.raises(ImportError, match="WeasyPrint"):
            pdf_export.render_pdf("analytics/pdf/herd_report.html", {})


class TestTasks:
    def test_storage_without_url(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        with mock.patch("django.core.files.storage.FileSystemStorage.url", side_effect=ValueError("no MEDIA_URL")):
            path = tasks._persist_pdf(b"%PDF", "x.pdf", "t1")
        assert path.startswith(f"{tasks.PDF_STORAGE_DIR}/t1/")

    def test_card_without_renderer(self):
        animal = AnimalFactory()
        with mock.patch.object(pdf_export, "generate_animal_card_pdf", side_effect=ImportError("weasyprint")):
            tasks.generate_animal_card_pdf_task.run(str(animal.pk), str(animal.tenant_id), "k1")
        assert "PDF" in tasks.get_status("k1")["error"]

    def test_herd_report_crash(self):
        animal = AnimalFactory()
        with mock.patch.object(pdf_export, "generate_herd_report_pdf", side_effect=RuntimeError("boom")):
            tasks.generate_herd_report_pdf_task.run(str(animal.tenant_id), None, "k2")
        assert tasks.get_status("k2")["status"] == "error"


class TestWebViews:
    def test_without_tenant(self):
        client = web(UserFactory(role="admin", tenant=None))
        assert client.get("/analytics/").status_code == 200
        assert client.get("/analytics/health/").context["tenant"] is None
        assert "error" in client.get("/analytics/pdf/herd/").context
        assert "error" in client.get(f"/analytics/pdf/animal/{AnimalFactory().pk}/").context

    def test_adg_per_group(self):
        animal = AnimalFactory()
        group = HousingGroupFactory(tenant=animal.tenant, species=animal.species)
        type(animal).objects.filter(pk=animal.pk).update(current_group=group)
        WeighingRecordFactory(animal=animal, weight=40, event_date=date.today() - timedelta(days=10))
        WeighingRecordFactory(animal=animal, weight=50, event_date=date.today())
        twin = AnimalFactory(tenant=animal.tenant, species=animal.species)
        type(twin).objects.filter(pk=twin.pk).update(current_group=group)
        WeighingRecordFactory(animal=twin, weight=40)
        WeighingRecordFactory(animal=twin, weight=41)  # тот же день — интервал 0, в привес не идёт
        resp = web(UserFactory(role="admin", tenant=animal.tenant)).get("/analytics/health/")
        adg = resp.context["metrics"]["adg_by_group"]
        assert adg[0]["animals_with_adg"] == 1

    @pytest.mark.parametrize("url", ["/analytics/pdf/herd/?species=sheep", "animal"])
    def test_broker_down(self, url):
        animal = AnimalFactory()
        if url == "animal":
            url = f"/analytics/pdf/animal/{animal.pk}/"
        client = web(UserFactory(role="admin", tenant=animal.tenant))
        with mock.patch("celery.app.task.Task.delay", side_effect=ConnectionError("broker")):
            resp = client.get(url)
        assert tasks.get_status(resp.context["task_key"])["status"] == "error"


def test_api_without_tenant():
    api = APIClient()
    api.force_authenticate(UserFactory(role="admin", tenant=None))
    for path, key in [("herd", "by_species"), ("weights", "monthly"), ("events", "summary"), ("groups", "groups")]:
        assert key in api.get(f"/api/analytics/{path}/").json()


def test_weights_split_by_species():
    """Средний вес овец и КРС не смешивается в одну линию."""
    from apps.core.tests.factories import SpeciesFactory

    sheep = AnimalFactory(species=SpeciesFactory(code="sheep", name="Овца"))
    cow = AnimalFactory(tenant=sheep.tenant, species=SpeciesFactory(code="cattle_dairy", name="Корова"))
    WeighingRecordFactory(animal=sheep, weight=50)
    WeighingRecordFactory(animal=cow, weight=500)
    api = APIClient()
    api.force_authenticate(UserFactory(role="admin", tenant=sheep.tenant))
    series = {s["species"]: s["points"] for s in api.get("/api/analytics/weights/").json()["monthly_by_species"]}
    assert series["Овца"][0]["avg_weight"] == 50 and series["Корова"][0]["avg_weight"] == 500
