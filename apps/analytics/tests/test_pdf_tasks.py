"""
Фоновые PDF-задачи (.full-review T-M1): успешный путь, чужое хозяйство,
сбой рендера — у каждого исхода финальный статус, файл лежит в каталоге
своего хозяйства (по нему media_views проверяет доступ).
"""
import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.analytics import pdf_export
from apps.analytics.tasks import generate_animal_card_pdf_task, generate_herd_report_pdf_task, get_status
from apps.core.tests.factories import AnimalFactory


@pytest.fixture
def fake_renderer(monkeypatch):
    monkeypatch.setattr(pdf_export, "generate_animal_card_pdf", lambda animal: b"%PDF-1.7 card")
    monkeypatch.setattr(pdf_export, "generate_herd_report_pdf", lambda tenant, species=None: b"%PDF-1.7 herd")


@pytest.mark.django_db
def test_animal_card_ready_and_stored_under_tenant(fake_renderer, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    animal = AnimalFactory()
    generate_animal_card_pdf_task.apply(kwargs={
        "animal_id": str(animal.pk), "tenant_id": str(animal.tenant_id), "task_key": "card-1"})

    status = get_status("card-1")
    assert status["status"] == "ready"
    assert status["filename"] == f"animal_{animal.inventory_number}.pdf"
    assert status["tenant_id"] == str(animal.tenant_id)
    stored = list((tmp_path / "pdfs" / "exports" / str(animal.tenant_id)).iterdir())
    assert len(stored) == 1 and stored[0].read_bytes() == b"%PDF-1.7 card"


@pytest.mark.django_db
def test_animal_of_other_tenant_is_not_found(fake_renderer):
    animal = AnimalFactory()
    other = TenantFactory()
    generate_animal_card_pdf_task.apply(kwargs={
        "animal_id": str(animal.pk), "tenant_id": str(other.pk), "task_key": "card-2"})
    assert get_status("card-2") == {"status": "error", "error": "Животное не найдено.",
                                    "user_id": None, "tenant_id": str(other.pk)}


@pytest.mark.django_db
def test_renderer_crash_gives_error_status_and_no_file(monkeypatch, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)

    def crash(animal):
        raise ValueError("bad font")

    monkeypatch.setattr(pdf_export, "generate_animal_card_pdf", crash)
    animal = AnimalFactory()
    generate_animal_card_pdf_task.apply(kwargs={
        "animal_id": str(animal.pk), "tenant_id": str(animal.tenant_id), "task_key": "card-3"})
    status = get_status("card-3")
    assert status["status"] == "error"
    assert "bad font" not in status["error"]  # подробности — в журнале, не пользователю
    assert not (tmp_path / "pdfs").exists()


@pytest.mark.django_db
def test_herd_report_ready(fake_renderer, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    animal = AnimalFactory()
    generate_herd_report_pdf_task.apply(kwargs={
        "tenant_id": str(animal.tenant_id), "species_code": animal.species.code, "task_key": "herd-1"})
    status = get_status("herd-1")
    assert status["status"] == "ready"
    assert status["filename"] == f"herd_report_{animal.species.code}.pdf"
    stored = list((tmp_path / "pdfs" / "exports" / str(animal.tenant_id)).iterdir())
    assert [p.read_bytes() for p in stored] == [b"%PDF-1.7 herd"]


@pytest.mark.django_db
def test_herd_report_missing_renderer(monkeypatch):
    def no_weasyprint(*args, **kwargs):
        raise ImportError("weasyprint")

    monkeypatch.setattr(pdf_export, "generate_herd_report_pdf", no_weasyprint)
    tenant = TenantFactory()
    generate_herd_report_pdf_task.apply(kwargs={"tenant_id": str(tenant.pk), "species_code": None,
                                                "task_key": "herd-2"})
    assert get_status("herd-2")["error"] == "Модуль формирования PDF недоступен на сервере."
