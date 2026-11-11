"""Веб-страницы выгрузок в гос-системы: сводка, создание, журнал, скачивание, права."""
import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cis.models import CountryProfile, GovExportJob
from apps.core.tests.factories import AnimalFactory


@pytest.fixture
def tenant_kz():
    return TenantFactory(country_code="KZ")


@pytest.mark.django_db
def test_country_profiles_loaded_by_migration():
    assert set(CountryProfile.objects.values_list("code", flat=True)) >= {"RU", "KZ", "BY", "UZ", "KG"}


@pytest.mark.django_db
def test_export_flow(client, tenant_kz, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    AnimalFactory(tenant=tenant_kz)
    client.force_login(UserFactory(tenant=tenant_kz, role="accountant"))

    page = client.get("/cis/")
    assert page.status_code == 200
    assert "Казахстан" in page.content.decode()

    resp = client.post("/cis/exports/create/", {"job_type": "animal_registry", "file_format": "csv",
                                                 "country_code": "KZ"})
    assert resp.status_code == 302
    job = GovExportJob.objects.get(tenant=tenant_kz)
    assert job.status == GovExportJob.Status.READY and job.record_count == 1

    assert client.get("/cis/exports/").status_code == 200
    download = client.get(f"/cis/exports/{job.pk}/download/")
    assert download.status_code == 200 and download.get("Content-Disposition", "").startswith("attachment")

    assert client.post(f"/cis/exports/{job.pk}/submitted/", {"note": "подано"}).status_code == 302
    job.refresh_from_db()
    assert job.status == GovExportJob.Status.SUBMITTED


@pytest.mark.django_db
def test_other_tenant_cannot_download(client, tenant_kz, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    owner = UserFactory(tenant=tenant_kz, role="accountant")
    client.force_login(owner)
    client.post("/cis/exports/create/", {"job_type": "animal_registry", "file_format": "csv"})
    job = GovExportJob.objects.get(tenant=tenant_kz)

    client.force_login(UserFactory(tenant=TenantFactory(), role="admin"))
    assert client.get(f"/cis/exports/{job.pk}/download/").status_code == 404


@pytest.mark.django_db
def test_vet_cannot_open_exports(client, tenant_kz):
    client.force_login(UserFactory(tenant=tenant_kz, role="vet"))
    assert client.get("/cis/").status_code == 403
