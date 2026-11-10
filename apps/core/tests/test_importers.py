"""
Импорт Excel и СЕЛЭКС (.full-review Q-H4, Q-H5, P-H2, T-H6).
"""
import io

import openpyxl
import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.core import async_status
from apps.core.importers import decode_text, import_rows, parse_excel, parse_seleks
from apps.core.models import Animal, Breed
from apps.core.tasks import import_animals_task
from apps.core.tests.factories import AnimalFactory, SpeciesFactory

SELEKS_HEADER = "ИНВНОМЕР;КЛИЧКА;ВИД;ПОРОДА;ПОЛ;ДАТА_РОЖДЕНИЯ;СТАТУС;ГРУППА;МАССА_КГ;RFID\n"


def _xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["inv", "name", "species", "breed", "sex", "dob", "rfid"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def tenant_user():
    user = UserFactory(role="admin")
    SpeciesFactory(code="sheep", name="Овца")
    return user


def test_seleks_decodes_utf8_and_cp1251_correctly():
    text = "ИНВ;Белка"
    assert decode_text(text.encode("utf-8")) == text
    assert decode_text(text.encode("cp1251")) == text
    assert decode_text(("﻿" + text).encode("utf-8")) == text


@pytest.mark.django_db
class TestImportRows:
    def test_bad_rows_do_not_break_good_ones(self, tenant_user):
        existing = AnimalFactory(tenant=tenant_user.tenant, rfid_tag="RF-1")
        raw = SELEKS_HEADER + "\n".join([
            "S-1;Белка;sheep;Романовская;КОР;01.02.2024;;;;RF-2",
            f"S-2;Дубль RFID;sheep;Романовская;КОР;01.02.2024;;;;{existing.rfid_tag}",
            "S-3;Без породы;sheep;;КОР;01.02.2024;;;;",
            "S-4;Будущее;sheep;Романовская;БЫК;01.02.2099;;;;",
            "S-1;Повтор номера;sheep;Романовская;БЫК;01.02.2024;;;;",
            "S-5;Стрелка;Овца;романовская;БЫК;2024-03-01;;;;",
        ])
        created, errors = import_rows(parse_seleks(raw.encode("cp1251")), tenant_user.tenant)
        assert created == 2
        assert {e["row"] for e in errors} == {3, 4, 5, 6}
        assert Animal.objects.get(inventory_number="S-1").name == "Белка"
        # порода по имени без учёта регистра — без дубля
        assert Breed.objects.filter(name__iexact="романовская").count() == 1

    def test_blank_breed_does_not_create_none_breed(self, tenant_user):
        rows = parse_excel(_xlsx([["E-1", "x", "sheep", None, "male", "2024-01-01", None]]))
        created, errors = import_rows(rows, tenant_user.tenant)
        assert created == 0 and errors
        assert not Breed.objects.filter(name__in=["None", ""]).exists()


@pytest.mark.django_db
class TestImportTask:
    def _run(self, user, raw, name, fmt):
        path = default_storage.save(f"imports/{name}", ContentFile(raw))
        import_animals_task.apply(kwargs={
            "file_path": path, "user_id": str(user.id), "tenant_id": str(user.tenant_id),
            "task_key": "import_t", "fmt": fmt,
        })
        return path, async_status.get_status("import_t")

    def test_excel_success_and_file_removed(self, tenant_user):
        path, result = self._run(tenant_user, _xlsx([["E-1", "x", "sheep", "Романовская", "male",
                                                      "2024-01-01", None]]), "a.xlsx", "excel")
        assert result["status"] == "success" and result["done"]
        assert not default_storage.exists(path)

    def test_unexpected_error_finishes_with_status(self, tenant_user, monkeypatch):
        from apps.core import importers

        def boom(*a, **k):
            raise RuntimeError("database exploded")

        monkeypatch.setattr(importers, "import_rows", boom)
        path, result = self._run(tenant_user, _xlsx([["E-1", "x", "sheep", "R", "male", "2024-01-01"]]),
                                 "b.xlsx", "excel")
        assert result["done"] and result["status"] == "danger"
        assert "внутренней ошибки" in result["message"]
        assert not default_storage.exists(path)

    def test_not_an_excel_file(self, tenant_user):
        _, result = self._run(tenant_user, b"not excel", "c.xlsx", "excel")
        assert result["status"] == "danger" and "Excel" in result["message"]

    def test_seleks_via_task(self, tenant_user):
        raw = (SELEKS_HEADER + "S-9;Белка;sheep;Романовская;КОР;01.02.2024;;;;").encode("utf-8")
        _, result = self._run(tenant_user, raw, "d.csv", "seleks")
        assert result["status"] == "success"
        assert Animal.objects.get(inventory_number="S-9").name == "Белка"


@pytest.mark.django_db
def test_import_status_visible_only_to_owner(tenant_user):
    async_status.set_status("import_x", {"status": "success", "done": True}, user_id=tenant_user.id)
    owner = Client()
    owner.force_login(tenant_user)
    assert owner.get("/import/status/import_x/").json()["status"] == "success"
    other = Client()
    other.force_login(UserFactory(role="admin", tenant=tenant_user.tenant))
    assert other.get("/import/status/import_x/").json()["status"] == "unknown"


@pytest.mark.django_db
def test_seleks_upload_is_async(tenant_user, monkeypatch):
    from apps.core import tasks

    calls = []
    monkeypatch.setattr(tasks.import_animals_task, "delay", lambda **kw: calls.append(kw))
    web = Client()
    web.force_login(tenant_user)
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload = SimpleUploadedFile("seleks.csv", SELEKS_HEADER.encode("utf-8"), content_type="text/csv")
    resp = web.post("/seleks/import/", {"file": upload})
    assert resp.status_code == 200
    assert len(calls) == 1 and calls[0]["fmt"] == "seleks"
    default_storage.delete(calls[0]["file_path"])
