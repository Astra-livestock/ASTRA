"""
Госотчётность СНГ, оставшиеся ветки: выгрузки всех адаптеров с периодом и
идентификаторами, ручная подача, сериализация JSON/XML, неподдерживаемые
типы выгрузки, профиль страны, форматирование и миграция профилей.
"""
import importlib
import json
from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.cis import locale_helpers, services
from apps.cis.adapters import get_adapter
from apps.cis.adapters.base import ExportPayload
from apps.cis.models import CountryProfile, GovExportJob
from apps.core.models import AnimalIdentifier
from apps.core.tests.factories import AnimalFactory
from apps.veterinary.models import VetDrug, VeterinaryAction

TODAY = timezone.localdate()
WEEK_AGO = TODAY - timedelta(days=7)


@pytest.fixture
def herd(db):
    tenant = TenantFactory()
    animal = AnimalFactory(tenant=tenant)
    for kind, value in (("uin", "RU0000000001"), ("ear_tag", "KZ12345")):
        AnimalIdentifier.objects.create(tenant=tenant, animal=animal, identifier_type=kind, value=value,
                                        applied_at=TODAY, is_primary=kind == "uin")
    drug = VetDrug.objects.create(tenant=tenant, name="Ивермек")
    VeterinaryAction.objects.create(tenant=tenant, animal=animal, action_type="treatment", drug=drug,
                                    event_date=TODAY, dose="1 мл")
    return tenant


@pytest.mark.parametrize("country", ["RU", "KZ", "BY", "UZ"])
def test_adapters_build_and_submit(herd, country):
    adapter = get_adapter(country)
    registry = adapter.build_animal_registry(tenant=herd, period_from=WEEK_AGO, period_to=TODAY)
    assert len(registry.rows) == 1 and any(registry.rows[0])
    events = adapter.build_vet_events(tenant=herd, period_from=WEEK_AGO, period_to=TODAY)
    assert len(events.rows) == 1
    outcome = adapter.submit(events, job=None)
    assert outcome.accepted is not None


class TestSerialization:
    payload = ExportPayload(headers=["a", "b"], rows=[["1", "<x>"]], metadata={"country": "RU"})

    def test_json_and_xml(self):
        body, ext = services.serialize_payload(self.payload, file_format=GovExportJob.Format.JSON)
        assert ext == "json" and json.loads(body)["rows"] == [["1", "<x>"]]
        body, ext = services.serialize_payload(self.payload, file_format=GovExportJob.Format.XML)
        assert ext == "xml" and b"<b>&lt;x&gt;</b>" in body and b"<country>RU</country>" in body

    def test_unknown_format(self):
        with pytest.raises(ValueError):
            services.serialize_payload(self.payload, file_format="pdf")


@pytest.mark.django_db
class TestJobs:
    def job(self, tenant, job_type, **kw):
        return GovExportJob.objects.create(tenant=tenant, country_code="RU", gov_system="vetis", job_type=job_type,
                                           file_format=GovExportJob.Format.CSV, **kw)

    def test_vet_events_and_unsupported(self, herd, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        job = services.run_export_job(self.job(herd, GovExportJob.JobType.VET_EVENTS))
        assert job.status == GovExportJob.Status.READY and job.record_count == 1
        assert services.run_export_job(job) is job  # повторный запуск готовой задачи — без изменений
        failed = services.run_export_job(self.job(herd, GovExportJob.JobType.TRANSFERS))
        assert failed.status == GovExportJob.Status.ERROR and "не поддерживается" in failed.error

    def test_profile_and_str(self):
        profile = services.get_or_create_country_profile("uz")
        assert profile.code == "UZ" and "UZS" in str(profile)
        assert services.get_or_create_country_profile("UZ") == profile
        job = GovExportJob(country_code="RU", gov_system="vetis", job_type="full", status="draft")
        assert str(job) == "RU/ВетИС / Хорриот (РФ): Полная выгрузка [Черновик]"


class TestFormatting:
    @pytest.mark.parametrize("func", [locale_helpers.format_currency, locale_helpers.format_weight,
                                      locale_helpers.format_quantity])
    def test_invalid_and_empty(self, func):
        assert func("abc") == "—" and func(None) == "—"


@pytest.mark.django_db
def test_profiles_migration_rollback():
    migration = importlib.import_module("apps.cis.migrations.0002_bootstrap_country_profiles")
    migration.remove_profiles(django_apps, None)
    assert not CountryProfile.objects.filter(code__in=["RU", "KZ", "BY", "UZ", "KG"]).exists()



@pytest.mark.django_db
def test_api_create_run_and_mark_submitted(herd, settings, tmp_path):
    from rest_framework.test import APIClient

    from apps.accounts.tests.factories import UserFactory

    settings.MEDIA_ROOT = str(tmp_path)
    api = APIClient()
    api.force_authenticate(UserFactory(role="admin", tenant=herd))
    created = api.post("/api/cis-export-jobs/", {"country_code": "RU", "gov_system": "vetis",
                                                 "job_type": "animal_registry", "file_format": "csv"}, format="json")
    assert created.status_code == 201 and created.json()["status"] == "draft"
    job_id = created.json()["id"]
    ran = api.post(f"/api/cis-export-jobs/{job_id}/run/")
    assert ran.json()["status"] == "ready" and ran.json()["record_count"] == 1
    marked = api.post(f"/api/cis-export-jobs/{job_id}/mark_submitted/", {"note": "подано"}, format="json")
    assert marked.json()["status"] == "submitted" and marked.json()["operator_note"] == "подано"


@pytest.mark.django_db
class TestWebEdges:
    def client_for(self, tenant):
        from django.test import Client

        from apps.accounts.tests.factories import UserFactory

        client = Client()
        client.force_login(UserFactory(role="admin", tenant=tenant))
        return client

    def test_without_tenant(self):
        client = self.client_for(None)
        assert client.get("/cis/").status_code == 200
        assert client.post("/cis/exports/create/").url == "/cis/"
        assert client.get("/cis/exports/").context["jobs"] == []

    def test_get_redirects_and_failed_export(self, herd, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        client = self.client_for(herd)
        assert client.get("/cis/exports/create/").url == "/cis/"
        resp = client.post("/cis/exports/create/", {"job_type": "full", "period_from": "bad", "period_to": TODAY},
                           follow=True)
        assert any("Ошибка" in str(m) for m in resp.context["messages"])
        job = GovExportJob.objects.get(tenant=herd)
        assert job.status == GovExportJob.Status.ERROR and job.period_from is None and job.period_to == TODAY
        assert client.get(f"/cis/exports/{job.pk}/submitted/").url == "/cis/exports/"
        assert client.get(f"/cis/exports/{job.pk}/download/").status_code == 404

    def test_download_missing_file(self, herd, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        job = GovExportJob.objects.create(tenant=herd, country_code="RU", gov_system="vetis",
                                          job_type="animal_registry", file_path="cis/gone.csv")
        assert self.client_for(herd).get(f"/cis/exports/{job.pk}/download/").status_code == 404
