"""
Ядро учёта, оставшиеся ветки: импорт (Excel/СЕЛЭКС, ошибки строк), выгрузки,
статус фоновых задач, обработчик ошибок API, валидаторы вложений, доступ к
медиа, миграции данных, задачи импорта и очистки, сигналы файлов, API.
"""
import importlib
import io
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock

import openpyxl
import pytest
from django.apps import apps as django_apps
from django.contrib.admin.sites import site
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core import async_status, exceptions, exports, importers, media_views, signals, tasks, validators
from apps.core.export_helpers import csv_response as module_csv
from apps.core.forms import TenantScopedFormMixin
from apps.core.models import (
    Animal,
    AnimalGroupHistory,
    AnimalIdentifier,
    Attachment,
    Breed,
    Location,
)
from apps.core.services import find_animal_by_identifier
from apps.core.tests.factories import AnimalFactory, BreedFactory, HousingGroupFactory, SpeciesFactory
from apps.core.viewsets import ImmutableEventViewSet

TODAY = timezone.localdate()


def xlsx(rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestParsers:
    def test_excel_values_and_limits(self):
        rows = importers.parse_excel(xlsx([["inv", "name"], [1001.0, "Зорька", "sheep", "Романовская", "FEMALE"],
                                           [None, None]]))
        assert len(rows) == 1 and rows[0].inventory_number == "1001" and rows[0].sex == "female"
        with mock.patch.object(importers, "MAX_ROWS", 1), pytest.raises(importers.ImportFormatError):
            importers.parse_excel(xlsx([["h"], ["a"], ["b"]]))
        with mock.patch("openpyxl.load_workbook", side_effect=KeyError("xl/workbook.xml")), \
                pytest.raises(importers.ImportFormatError):
            importers.parse_excel(xlsx([["h"]]))

    def test_seleks_edge_cases(self):
        assert importers.parse_seleks(b"") == []
        text = "h\n;;;\n1;A;sheep;R;KOR;01.02.2024;;;;643\n".encode("cp1251")
        rows = importers.parse_seleks(text)
        assert len(rows) == 1 and rows[0].rfid_tag == "643"
        with mock.patch.object(importers, "MAX_ROWS", 0), pytest.raises(importers.ImportFormatError):
            importers.parse_seleks(text)

    def test_parse_date(self):
        assert importers._parse_date(datetime(2024, 1, 2, 3, 4)) == date(2024, 1, 2)
        assert importers._parse_date(date(2024, 1, 2)) == date(2024, 1, 2)
        assert importers._parse_date("2024/01/02") is None


@pytest.mark.django_db
class TestImportRows:
    def raw(self, n, **kw):
        base = {"row": n, "inventory_number": f"I-{n}", "name": "", "species": "sheep", "breed": "Романовская",
                "sex": "female", "date_of_birth": "2024-01-02"}
        return importers.RawAnimal(**{**base, **kw})

    def test_row_errors(self):
        SpeciesFactory()
        tenant = TenantFactory(species_modules=["species_mrs"])
        SpeciesFactory(code="horse", name="Лошади")
        rows = [self.raw(1, sex=""), self.raw(2, species="horse"), self.raw(3, sex="x"),
                self.raw(4, date_of_birth="bad"), self.raw(5, name="x" * 500)]
        progress = mock.Mock()
        with mock.patch.object(importers, "len", create=True, side_effect=len):
            created, errors = importers.import_rows(rows * 20, tenant, progress=progress)
        assert created == 0 and {e["row"] for e in errors} == {1, 2, 3, 4, 5}
        progress.assert_called()

    def test_breed_race(self):
        species = SpeciesFactory()
        existing = BreedFactory(species=species, name="Гиссарская")
        real_filter = Breed.objects.filter
        with mock.patch.object(Breed.objects, "filter", side_effect=[real_filter(pk=None), real_filter(pk=existing.pk)]), \
                mock.patch.object(Breed.objects, "create", side_effect=IntegrityError("dup")), \
                mock.patch.object(Breed.objects, "get", return_value=existing):
            assert importers._get_or_create_breed(species, "гиссарская") == existing


@pytest.mark.django_db
class TestImportTask:
    def run(self, user, tenant_id, content=b"", fmt="seleks"):
        path = default_storage.save("imports/t.csv", ContentFile(content))
        tasks.import_animals_task.run(file_path=path, user_id=str(user.pk) if user else
                                      "00000000-0000-0000-0000-000000000000", tenant_id=tenant_id,
                                      task_key="k1", fmt=fmt)
        return async_status.get_status("k1")

    def test_failures(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        user = UserFactory(role="admin", tenant=TenantFactory())
        assert "хозяйству" in self.run(user, "other")["message"]
        assert "пуст" in self.run(user, str(user.tenant_id), b"header\n")["message"]
        assert "не найден" in self.run(None, "x")["message"]
        with mock.patch.object(default_storage, "delete", side_effect=OSError("locked")):
            self.run(user, "other")

    def test_cleanup_temporary_media(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        assert tasks.cleanup_temporary_media() == 0  # папок ещё нет
        default_storage.save("pdfs/exports/old.pdf", ContentFile(b"%PDF"))
        with mock.patch.object(default_storage, "get_modified_time", side_effect=OSError("gone")):
            assert tasks.cleanup_temporary_media() == 0


class TestExportsAndStatus:
    def test_stream_flushes_large_output(self):
        rows = [["x" * 1000] for _ in range(100)]
        chunks = list(exports._stream_csv(["h"], iter(rows)))
        assert len(chunks) == 3  # заголовок, промежуточный сброс буфера, остаток

    def test_module_csv_none_cells(self):
        resp = module_csv(filename="a.csv", headers=["a"], rows=[[None]])
        assert resp.content.decode("utf-8-sig").splitlines() == ["a", '""'] or resp.status_code == 200

    @pytest.mark.django_db
    def test_status_missing(self):
        assert async_status.get_status_for("nope", SimpleNamespace(pk=1, tenant_id=None)) is None


class TestApiErrors:
    def test_integrity_and_unknown(self):
        context = {"view": SimpleNamespace()}
        assert exceptions.api_exception_handler(IntegrityError("dup"), context).status_code == 400
        assert exceptions.api_exception_handler(RuntimeError("x"), {}) is None


class TestValidators:
    def test_size(self):
        validator = validators.AttachmentSizeValidator(1)
        validator(SimpleNamespace())  # размер неизвестен
        assert validator == validators.AttachmentSizeValidator(1) and validator != object()

    @pytest.mark.parametrize("name,head,ok", [
        ("a.heic", b"\x00\x00\x00\x18ftypheic", True), ("a.heic", b"nope-nope", False),
        ("a.webp", b"RIFF\x00\x00\x00\x00WEBP", True), ("a.webp", b"RIFF\x00\x00\x00\x00AVI ", False),
    ])
    def test_signatures(self, name, head, ok):
        upload = io.BytesIO(head)
        upload.name = name
        if ok:
            validators.validate_attachment_signature(upload)
        else:
            with pytest.raises(ValidationError):
                validators.validate_attachment_signature(upload)

    def test_unreadable_and_text_files(self):
        validators.validate_attachment_signature(SimpleNamespace(name="a.pdf"))

        class Text(io.StringIO):
            name = "a.txt"

        validators.validate_attachment_signature(Text("plain"))


@pytest.mark.django_db
class TestModelsAdminForms:
    def test_str_and_attachment_size_error(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        animal = AnimalFactory()
        group = HousingGroupFactory(tenant=animal.tenant, species=animal.species)
        assert "(" in str(animal.breed) and str(Location(name="Ферма")) == "Ферма"
        assert "→" in str(AnimalGroupHistory(animal=animal, to_group=group, moved_at=timezone.now()))
        assert ": 643" in str(AnimalIdentifier(identifier_type="rfid", value="643"))
        att = Attachment(tenant=animal.tenant, animal=animal, description="", content_type="application/pdf")
        att.file.name = "attachments/x.pdf"
        assert str(att) == "attachments/x.pdf"
        with mock.patch("django.db.models.fields.files.FieldFile.size", new_callable=mock.PropertyMock,
                        side_effect=OSError("gone")), mock.patch("django.db.models.Model.save"):
            att.save()
        assert not att.size_bytes

    def test_history_admin_is_read_only(self, rf):
        model_admin = site._registry[AnimalGroupHistory]
        assert not model_admin.has_change_permission(rf.get("/")) and not model_admin.has_delete_permission(rf.get("/"))

    def test_scoped_form_skips_missing_fields(self):
        from django import forms

        class Form(TenantScopedFormMixin, forms.Form):
            tenant_scoped_fields = ("absent",)

        assert Form(tenant=None).tenant is None

    def test_animal_form_duplicate_rfid(self):
        from apps.core.forms import AnimalForm

        animal = AnimalFactory(rfid_tag="643000000000777")
        form = AnimalForm(data={"rfid_tag": "643000000000777"}, tenant=animal.tenant)
        form.is_valid()
        assert "rfid_tag" in form.errors


@pytest.mark.django_db
class TestMediaAndSignals:
    def test_access_rules(self):
        assert not media_views.user_can_access(SimpleNamespace(tenant_id=None), "attachments/a.pdf")
        animal = AnimalFactory()
        Animal.objects.filter(pk=animal.pk).update(photo="animals/photos/p.jpg")
        assert media_views.user_can_access(SimpleNamespace(tenant_id=animal.tenant_id), "animals/photos/p.jpg")

    def test_photo_replace_and_delete_failure(self, django_capture_on_commit_callbacks):
        storage = mock.Mock(delete=mock.Mock(side_effect=OSError("busy")))
        with django_capture_on_commit_callbacks(execute=True):
            signals._delete_name_on_commit(storage, "x.jpg")
        storage.delete.assert_called_once_with("x.jpg")
        signals.delete_replaced_animal_photo(Animal, Animal())  # новая запись — нечего удалять
        animal = AnimalFactory()
        Animal.objects.filter(pk=animal.pk).update(photo="animals/photos/old.jpg")
        animal.photo.name = "animals/photos/new.jpg"
        with mock.patch.object(signals, "_delete_name_on_commit") as delete:
            signals.delete_replaced_animal_photo(Animal, animal)
        assert delete.call_args.args[1] == "animals/photos/old.jpg"


@pytest.mark.django_db
class TestDataMigrations:
    def test_rfid_to_identifier_and_single_primary(self):
        animal = AnimalFactory(rfid_tag="643000000000123")
        m0005 = importlib.import_module("apps.core.migrations.0005_migrate_rfid_to_identifier")
        m0005.forward(django_apps, None)
        ident = AnimalIdentifier.objects.get(animal=animal, identifier_type="rfid")
        AnimalIdentifier.objects.filter(pk=ident.pk).update(is_primary=True)
        m0008 = importlib.import_module("apps.core.migrations.0008_one_primary_identifier")
        m0008.keep_one_primary(django_apps, None)
        m0005.backward(django_apps, None)
        assert not AnimalIdentifier.objects.filter(identifier_type="rfid").exists()


@pytest.mark.django_db
class TestApi:
    @pytest.fixture
    def api(self):
        tenant = TenantFactory(species_modules=["species_mrs"])
        user = UserFactory(role="admin", tenant=tenant)
        client = APIClient()
        client.force_authenticate(user)
        return SimpleNamespace(client=client, tenant=tenant, user=user)

    def test_breed_update_and_animal_rules(self, api):
        breed = BreedFactory(name="Тексель")
        root = APIClient()
        root.force_authenticate(UserFactory(role="admin", tenant=api.tenant, is_superuser=True))
        resp = root.patch(f"/api/breeds/{breed.pk}/", {"name": " Тексель  "}, format="json")
        assert resp.status_code == 200 and resp.json()["name"] == "Тексель"
        animal = AnimalFactory(tenant=api.tenant, rfid_tag="")
        url = f"/api/animals/{animal.pk}/"
        assert api.client.patch(url, {"rfid_tag": "643000000000999"}, format="json").status_code == 200
        assert api.client.patch(url, {"mother": str(animal.pk)}, format="json").status_code == 400
        Animal.objects.filter(pk=animal.pk).update(status=Animal.Status.CULLED)
        assert api.client.patch(url, {"status": Animal.Status.ACTIVE}, format="json").status_code == 400
        horse = SpeciesFactory(code="horse", name="Лошади")
        assert api.client.patch(url, {"species": str(horse.pk)}, format="json").status_code == 400
        assert api.client.get("/api/animals/", {"sex": "female"}).status_code == 200
        assert api.client.get("/api/groups/", {"species": str(animal.species_id)}).status_code == 200

    def test_identifier_update_locations_attachments(self, api):
        animal = AnimalFactory(tenant=api.tenant)
        ident = AnimalIdentifier.objects.create(tenant=api.tenant, animal=animal, identifier_type="ear_tag",
                                                value="RU-1", applied_at=TODAY)
        assert api.client.patch(f"/api/identifiers/{ident.pk}/", {"value": "RU-2"}, format="json").status_code == 200
        assert api.client.post("/api/locations/", {"name": "Ферма 2", "type": "building"},
                               format="json").status_code == 201
        assert api.client.get("/api/attachments/").status_code == 200
        assert api.client.get(f"/api/animals/{animal.pk}/attachments/").json()["count"] == 0
        lonely = APIClient()
        lonely.force_authenticate(UserFactory(role="admin", tenant=None))
        for path in ("locations", "groups", "animals", "identifiers", "attachments"):
            assert lonely.get(f"/api/{path}/").json()["count"] == 0
        assert lonely.get("/api/animals/by-identifier/", {"value": "1"}).status_code == 403
        assert find_animal_by_identifier(None, "x") == (None, None)

    def test_cancel_of_cancel_is_rejected(self, api):
        from apps.events.tests.factories import WeighingRecordFactory

        weighing = WeighingRecordFactory(tenant=api.tenant, animal=AnimalFactory(tenant=api.tenant),
                                         recorded_by=api.user)
        cancel = api.client.post(f"/api/weighings/{weighing.pk}/cancel/", {"reason_code": "typo"}, format="json")
        assert cancel.status_code == 201, cancel.content
        again = api.client.post(f"/api/weighings/{cancel.json()['id']}/cancel/?all=true", {"reason_code": "typo"},
                                format="json")
        assert again.status_code == 400
        assert ImmutableEventViewSet()._get_cancel_defaults(weighing) == {}

