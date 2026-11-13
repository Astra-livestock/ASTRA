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
        assert str(job) == "RU/vetis: full [draft]"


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

