"""
Ошибки не проглатываются (.full-review 01c: M1–M5, M8–M11).
"""
import ast
import glob
import os

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core import async_status
from apps.integration.transport.envelope import parse_receive_response, parse_submit_response
from apps.integration.transport.exceptions import VetisFault, VetisTransportError


def test_every_logger_error_keeps_traceback():
    """M1: каждый logger.error в коде приложения передаёт exc_info."""
    missing = []
    for path in glob.glob(os.path.join(settings.BASE_DIR, "apps", "**", "*.py"), recursive=True):
        if f"{os.sep}tests{os.sep}" in path or f"{os.sep}migrations{os.sep}" in path:
            continue
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "error" and getattr(node.func.value, "id", "") == "logger"
                    and not any(k.arg == "exc_info" for k in node.keywords)):
                missing.append(f"{os.path.relpath(path, settings.BASE_DIR)}:{node.lineno}")
    assert missing == []


class TestEnvelopeClassification:
    """M9: не-XML и ответ без статуса — ошибки, а не «UNKNOWN» на 3 дня."""

    def test_html_instead_of_xml_is_transport_error(self):
        with pytest.raises(VetisTransportError):
            parse_submit_response(b"<html><body>502 Bad Gateway")
        with pytest.raises(VetisTransportError):
            parse_receive_response(b"not xml at all")

    def test_missing_status_is_fault(self):
        xml = b"<Envelope><Body><receiveApplicationResultResponse/></Body></Envelope>"
        with pytest.raises(VetisFault):
            parse_receive_response(xml)


@pytest.mark.django_db
def test_dictionary_refresh_reports_total_failure(monkeypatch):
    """M5: если не обновился ни один справочник — задача падает, а не «completed»."""
    from apps.integration import dictionaries
    from apps.integration.tasks import refresh_vetis_dictionaries

    monkeypatch.setattr(dictionaries, "refresh_all_dictionaries", lambda: [])
    with pytest.raises(RuntimeError):
        refresh_vetis_dictionaries()


@pytest.mark.django_db
def test_reconciliation_apply_failure_is_recorded(monkeypatch):
    """M4: сбой применения пишется в checkpoint, окно синхронизации не сдвигается."""
    from apps.integration import reconciliation
    from apps.integration.models import ReconciliationCheckpoint
    from apps.integration.transport.base import ChangeRecord
    from apps.integration.transport.mock_client import MockVetisClient

    MockVetisClient.reset()
    tenant = TenantFactory()
    MockVetisClient.inject_change("animal", ChangeRecord(
        entity_guid="g", record_uuid="r", change_type="UPDATED",
        modified_at=timezone.now().isoformat(), payload={},
    ))

    def boom(*a, **k):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(reconciliation, "_apply_change", boom)
    summary = reconciliation.pull_changes(tenant, "animal", client=MockVetisClient())
    MockVetisClient.reset()
    assert summary.failed == 1
    cp = ReconciliationCheckpoint.objects.get(tenant=tenant, entity_type="animal")
    assert "db hiccup" in cp.last_error and cp.last_synced_at is None


@pytest.mark.django_db
def test_pdf_unknown_species_is_error_not_whole_herd():
    """M3."""
    from apps.analytics.tasks import _set_status, generate_herd_report_pdf_task, get_status

    tenant = TenantFactory()
    _set_status("herd_pdf_x", {"status": "queued"}, str(tenant.id))
    generate_herd_report_pdf_task.apply(kwargs={"tenant_id": str(tenant.id), "species_code": "unicorn",
                                                "task_key": "herd_pdf_x"})
    status = get_status("herd_pdf_x")
    assert status["status"] == "error" and "unicorn" in status["error"]


@pytest.mark.django_db
def test_broker_down_on_import_gives_message_not_500(monkeypatch, tmp_path, settings):
    """M8: брокер недоступен — сообщение, без 500 и без оставленного файла."""
    from apps.core import tasks

    settings.MEDIA_ROOT = tmp_path

    def broker_down(**kwargs):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(tasks.import_animals_task, "delay", broker_down)
    user = UserFactory(role="admin")
    web = Client()
    web.force_login(user)
    resp = web.post("/import/", {"file": SimpleUploadedFile("a.xlsx", b"PK\x03\x04x")}, follow=True)
    assert resp.status_code == 200
    assert "временно недоступна" in resp.content.decode()
    assert not list((tmp_path / "imports").glob("*")) if (tmp_path / "imports").exists() else True


@pytest.mark.django_db
def test_import_error_list_is_marked_truncated(tmp_path, settings):
    """M11: «показаны первые 50 из N»."""
    import io

    import openpyxl
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    from apps.core.tasks import import_animals_task

    settings.MEDIA_ROOT = tmp_path
    user = UserFactory(role="admin")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["inv", "name", "species", "breed", "sex", "dob"])
    for i in range(60):
        ws.append([f"X{i}", "", "nope", "b", "male", "2024-01-01"])
    buf = io.BytesIO()
    wb.save(buf)
    path = default_storage.save("imports/t.xlsx", ContentFile(buf.getvalue()))
    import_animals_task.apply(kwargs={"file_path": path, "user_id": str(user.id),
                                      "tenant_id": str(user.tenant_id), "task_key": "imp_t"})
    result = async_status.get_status("imp_t")
    assert "Показаны первые 50 ошибок из 60" in result["message"]
    assert len(result["errors"]) == 50


def test_mock_warns_when_cache_down(monkeypatch):
    """M10."""
    from apps.integration.transport import mock_client

    warnings = []
    monkeypatch.setattr(mock_client.logger, "warning", lambda event, **kw: warnings.append(event))

    class Broken:
        def get(self, *a, **k):
            raise ConnectionError("down")

    monkeypatch.setattr("django.core.cache.cache", Broken())
    assert mock_client._cache_get("x") is None
    assert "mock_vetis_cache_unavailable" in warnings


def test_vetis_xml_parser_does_not_expand_external_entities(tmp_path):
    """D-M10: внешние сущности (XXE) в ответе ВетИС не раскрываются."""
    from apps.integration.transport.envelope import safe_fromstring

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    xml = (f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///{secret.as_posix()}">]>'
           f"<r>&x;</r>").encode()
    root = safe_fromstring(xml)
    assert "TOP-SECRET" not in (root.text or "")


def test_prod_env_with_t2_url_warns(settings):
    from apps.integration.checks import vetis_url_matches_env

    settings.VETIS_ENV = "prod"
    settings.VETIS_BASE_URL = "https://api2.vetrf.ru:8002/platform/services/2.1/ApplicationManagementService"
    assert [w.id for w in vetis_url_matches_env(None)] == ["integration.W002"]
    settings.VETIS_BASE_URL = "https://api.vetrf.ru/platform/services/2.1/ApplicationManagementService"
    assert vetis_url_matches_env(None) == []
