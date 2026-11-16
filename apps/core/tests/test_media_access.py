"""
Доступ к пользовательским файлам (/media/) и XSS в шаблонах
(.full-review: S-H1, S-H2, T-H4, M-5).
"""
import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client, override_settings

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Attachment
from apps.core.tests.factories import AnimalFactory


def _login(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def attachment():
    user = UserFactory(role="admin")
    animal = AnimalFactory(tenant=user.tenant)
    att = Attachment(animal=animal, tenant=user.tenant, uploaded_by=user, description="скан")
    att.file.save("secret.txt", ContentFile(b"top secret"), save=True)
    yield user, att
    att.file.delete(save=False)


@pytest.mark.django_db(transaction=True)
class TestProtectedMedia:
    def test_anonymous_is_redirected_to_login(self, attachment):
        _, att = attachment
        resp = Client().get(att.file.url)
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_other_tenant_gets_404(self, attachment):
        _, att = attachment
        stranger = UserFactory(role="admin", tenant=TenantFactory())
        assert _login(stranger).get(att.file.url).status_code == 404

    def test_owner_gets_file(self, attachment):
        owner, att = attachment
        resp = _login(owner).get(att.file.url)
        assert resp.status_code == 200
        assert b"".join(resp.streaming_content) == b"top secret"
        assert resp["X-Content-Type-Options"] == "nosniff"
        resp.close()

    @override_settings(MEDIA_ACCEL_REDIRECT=True)
    def test_prod_mode_delegates_to_nginx(self, attachment):
        owner, att = attachment
        resp = _login(owner).get(att.file.url)
        assert resp.status_code == 200
        assert resp["X-Accel-Redirect"] == f"/protected-media/{att.file.name}"
        assert resp.content == b""

    def test_path_traversal_is_404(self, attachment):
        owner, _ = attachment
        client = _login(owner)
        for path in ("/media/../config/settings/base.py", "/media/attachments/../../manage.py",
                     "/media/imports/x.xlsx"):
            assert client.get(path).status_code == 404

    def test_pdf_visible_only_to_own_tenant(self):
        owner = UserFactory(role="viewer")
        stranger = UserFactory(role="viewer", tenant=TenantFactory())
        path = default_storage.save(f"pdfs/exports/{owner.tenant_id}/r.pdf", ContentFile(b"%PDF-1.4"))
        try:
            resp = _login(owner).get(f"/media/{path}")
            assert resp.status_code == 200
            resp.close()
            assert _login(stranger).get(f"/media/{path}").status_code == 404
        finally:
            default_storage.delete(path)

    def test_cv_files_visible_only_to_own_tenant(self):
        """Видео, отчёты и превью CV открываются своему хозяйству, чужому — 404."""
        from apps.cameras.tests.factories import CameraDeviceFactory, RecordingSessionFactory
        from apps.cv.models import UploadedVideo

        owner = UserFactory(role="admin")
        stranger = UserFactory(role="admin", tenant=TenantFactory())
        video = UploadedVideo.objects.create(tenant=owner.tenant, original_name="a.mp4", size_bytes=1)
        recording = RecordingSessionFactory(camera=CameraDeviceFactory(tenant=owner.tenant), tenant=owner.tenant)
        paths = [default_storage.save(name, ContentFile(b"data")) for name in (
            f"cv_reports/{owner.tenant_id}/{video.pk}/events.csv",
            f"cv_live/{video.pk}/latest.jpg",
            f"recordings/{recording.pk}/rgb.mp4",
            "cv_live/не-uuid/latest.jpg",
            "cv_lab/reports/00000000-0000-0000-0000-000000000000/report.pdf",
        )]
        try:
            for path in paths[:3]:
                resp = _login(owner).get(f"/media/{path}")
                assert resp.status_code == 200, path
                resp.close()
                assert _login(stranger).get(f"/media/{path}").status_code == 404, path
            for path in paths[3:]:
                assert _login(owner).get(f"/media/{path}").status_code == 404, path
        finally:
            for path in paths:
                default_storage.delete(path)

    def test_deleting_attachment_removes_file(self, attachment):
        _, att = attachment
        name = att.file.name
        assert default_storage.exists(name)
        att.delete()
        assert not default_storage.exists(name)


@pytest.mark.django_db
def test_pdf_status_hidden_from_other_tenant():
    from apps.analytics.tasks import _set_status

    owner = UserFactory(role="viewer")
    stranger = UserFactory(role="viewer", tenant=TenantFactory())
    _set_status("herd_pdf_test", {"status": "ready", "url": "/media/x.pdf"}, str(owner.tenant_id))
    assert _login(owner).get("/analytics/pdf/status/herd_pdf_test/").json()["status"] == "ready"
    assert _login(stranger).get("/analytics/pdf/status/herd_pdf_test/").json()["status"] == "unknown"


@pytest.mark.django_db
def test_cleanup_removes_old_temporary_files(monkeypatch):
    from datetime import timedelta

    from django.utils import timezone

    from apps.core.tasks import cleanup_temporary_media

    old = default_storage.save("pdfs/exports/t/old.pdf", ContentFile(b"x"))
    fresh = default_storage.save("imports/fresh.xlsx", ContentFile(b"x"))
    real = default_storage.get_modified_time
    monkeypatch.setattr(
        default_storage, "get_modified_time",
        lambda name: timezone.now() - timedelta(days=2) if name == old else real(name),
    )
    try:
        cleanup_temporary_media()
        assert not default_storage.exists(old)
        assert default_storage.exists(fresh)
    finally:
        default_storage.delete(fresh)


@pytest.mark.parametrize("template", ["pwa/scan.html", "core/import.html"])
def test_templates_escape_server_data(template):
    """Данные из ответа сервера не вставляются в innerHTML без escapeHtml."""
    import re
    from pathlib import Path

    from django.conf import settings

    source = (Path(settings.BASE_DIR) / "templates" / template).read_text(encoding="utf-8")
    raw = re.findall(r"\$\{(?:a|e|data)\.(?:name|inventory_number|species|breed|current_group|status|message|error|url)\}",
                     source)
    assert raw == [], f"неэкранированные вставки: {raw}"


@pytest.mark.django_db
def test_remote_storage_gets_short_signed_redirect(monkeypatch):
    """S3/SeaweedFS: после проверки прав — редирект на подписанную ссылку."""
    from apps.core import media_views

    owner = UserFactory(role="viewer")
    path = f"pdfs/exports/{owner.tenant_id}/r.pdf"

    class FakeS3:
        def exists(self, name):
            return name == path

        def url(self, name):
            return f"https://s3.local/{name}?X-Amz-Signature=abc"

    monkeypatch.setattr(media_views, "default_storage", FakeS3())
    resp = _login(owner).get(f"/media/{path}")
    assert resp.status_code == 302 and "X-Amz-Signature" in resp["Location"]


def test_logs_include_tracebacks_in_json():
    import json
    import logging

    from config.settings.base import build_log_formatter

    formatter = logging.config.dictConfigClass({"version": 1}).configure_custom(build_log_formatter(json=True))
    try:
        raise ValueError("boom")
    except ValueError:
        import sys
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    payload = json.loads(formatter.format(record))
    assert "boom" in json.dumps(payload["exception"], ensure_ascii=False)


@pytest.mark.django_db
def test_pdf_page_refresh_reuses_running_task(monkeypatch):
    """M-18: обновление страницы не ставит новую PDF-задачу, пока прежняя актуальна."""
    from apps.analytics import web_views

    calls = []
    monkeypatch.setattr(web_views.generate_animal_card_pdf_task, "delay", lambda **kw: calls.append(kw))
    user = UserFactory(role="viewer")
    animal = AnimalFactory(tenant=user.tenant)
    web = _login(user)
    first = web.get(f"/analytics/pdf/animal/{animal.id}/").context["task_key"]
    second = web.get(f"/analytics/pdf/animal/{animal.id}/").context["task_key"]
    assert first == second and len(calls) == 1


@pytest.mark.django_db
def test_invalid_upload_leaves_no_file(tmp_path, settings):
    """A-21: проверка до сохранения — отклонённый файл не остаётся на диске."""
    from django.core.files.uploadedfile import SimpleUploadedFile
    from rest_framework.test import APIClient

    settings.MEDIA_ROOT = tmp_path
    user = UserFactory(role="admin")
    api = APIClient()
    api.force_authenticate(user=user)
    animal = AnimalFactory(tenant=user.tenant)
    resp = api.post("/api/attachments/", {
        "animal": str(animal.id), "description": "x",
        "file": SimpleUploadedFile("evil.pdf", b"<html><script>alert(1)</script>"),
    }, format="multipart")
    assert resp.status_code == 400
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
