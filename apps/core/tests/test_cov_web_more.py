"""
Веб-страницы учёта, оставшиеся ветки: дашборд для ролей без доступа к
поголовью, создание пород, групп и перемещений, выгрузки CSV/XLSX/СЕЛЭКС,
service worker PWA, сканер без хозяйства и ограничение размера импорта.
"""
import io
from datetime import date
from unittest import mock

import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Breed, HousingGroup
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory, LocationFactory, SpeciesFactory
from apps.events.models import TransferRecord

pytestmark = pytest.mark.django_db
TODAY = date.today().isoformat()


@pytest.fixture
def tenant():
    return TenantFactory(species_modules=["species_mrs"])


@pytest.fixture
def admin(client, tenant):
    user = UserFactory(role="admin", tenant=tenant)
    client.force_login(user)
    return user


def login(role, tenant=None):
    client = Client()
    client.force_login(UserFactory(role=role, tenant=tenant))
    return client


class TestDashboard:
    def test_roles_without_herd_access(self, tenant):
        assert login("support", tenant).get("/").url == reverse("outbox_list")
        user = UserFactory(role="viewer", tenant=tenant)
        User.objects.filter(pk=user.pk).update(role="nobody")
        client = Client()
        client.force_login(user)
        assert client.get("/").status_code == 403

    def test_without_tenant(self):
        assert login("admin").get("/").context["tenant"] is None


class TestCreateForms:
    def test_breed(self, client, admin):
        species = SpeciesFactory()
        assert client.get(reverse("breed_create")).status_code == 200
        resp = client.post(reverse("breed_create"), {"species": species.pk, "name": "Романовская"})
        assert resp.status_code == 302 and Breed.objects.filter(name="Романовская").exists()

    def test_group(self, client, admin, tenant):
        assert client.get(reverse("group_create")).status_code == 200
        resp = client.post(reverse("group_create"), {"name": "Загон 7", "species": SpeciesFactory().pk,
                                                     "location": LocationFactory(tenant=tenant).pk, "capacity": 30})
        assert resp.status_code == 302 and HousingGroup.objects.get(name="Загон 7").tenant == tenant

    def test_transfer(self, client, admin, tenant):
        animal = AnimalFactory(tenant=tenant)
        group = HousingGroupFactory(tenant=tenant, species=animal.species)
        page = client.get(reverse("transfer_create"), {"animal": str(animal.pk)})
        assert page.context["selected_animal_obj"] == animal
        assert client.get(reverse("transfer_create"), {"animal": "nope"}).context["selected_animal_obj"] is None
        resp = client.post(reverse("transfer_create"), {"animal": animal.pk, "event_date": TODAY,
                                                         "to_group": group.pk})
        assert resp.status_code == 302
        transfer = TransferRecord.objects.get(animal=animal)
        assert transfer.to_group == group and transfer.from_group == animal.current_group


class TestExports:
    def test_page_and_files(self, client, admin, tenant):
        animal = AnimalFactory(tenant=tenant)
        assert client.get(reverse("export_animals")).status_code == 200
        query = {"species": animal.species.code, "status": animal.status}
        csv = client.get(reverse("export_animals_file"), {**query, "format": "csv"})
        assert animal.inventory_number in b"".join(csv.streaming_content).decode("utf-8-sig")
        xlsx = client.get(reverse("export_animals_file"), {**query, "format": "xlsx"})
        sheet = openpyxl.load_workbook(io.BytesIO(xlsx.content)).active
        assert sheet.max_row == 2
        seleks = client.get(reverse("export_seleks"), {"species": animal.species.code})
        assert animal.inventory_number in b"".join(seleks.streaming_content).decode("cp1251")

    def test_without_tenant(self):
        client = login("admin")
        assert client.get(reverse("export_animals_file")).status_code == 400
        assert client.get(reverse("export_seleks")).status_code == 400


class TestPwaAndImport:
    def test_service_worker(self, client):
        resp = client.get("/sw.js")
        assert resp["Service-Worker-Allowed"] == "/" and resp["Cache-Control"] == "no-cache"
        resp.close()

    def test_lookup_without_tenant(self):
        assert login("admin").get("/m/lookup/", {"value": "1"}).status_code == 403

    def test_import_too_large(self, client, admin):
        upload = SimpleUploadedFile("big.csv", b"x")
        with mock.patch("apps.core.web_views.imports.MAX_IMPORT_UPLOAD_MB", 0):
            resp = client.post(reverse("import_seleks"), {"file": upload})
        assert resp.context["task_key"] is None
        assert any("МБ" in str(m) for m in resp.context["messages"])
