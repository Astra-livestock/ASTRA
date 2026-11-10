"""
Веб-формы (.full-review F-M6): ввод разбирают Django Forms — неверные
значения дают понятную ошибку, а не молчаливую подстановку.
"""
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.core.models import AnimalIdentifier, Attachment
from apps.core.tests.factories import AnimalFactory


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _messages(resp):
    return [str(m) for m in resp.context["messages"]]


@pytest.mark.django_db
class TestIdentifierForm:
    def test_bad_date_is_error_and_nothing_saved(self):
        admin = UserFactory(role="admin")
        animal = AnimalFactory(tenant=admin.tenant)
        resp = _client(admin).post(reverse("identifier_create", args=[animal.pk]), {
            "identifier_type": "ear_tag", "value": "RU-1", "applied_at": "31.31.2026",
        }, follow=True)
        assert any("Дата установки" in m for m in _messages(resp))
        assert not AnimalIdentifier.objects.filter(animal=animal).exists()

    def test_valid_identifier_saved_with_today_by_default(self):
        from django.utils import timezone

        admin = UserFactory(role="admin")
        animal = AnimalFactory(tenant=admin.tenant)
        _client(admin).post(reverse("identifier_create", args=[animal.pk]), {
            "identifier_type": "ear_tag", "value": "  RU-2  ", "is_primary": "on",
        })
        identifier = AnimalIdentifier.objects.get(animal=animal)
        assert (identifier.value, identifier.is_primary, identifier.applied_at) == (
            "RU-2", True, timezone.localdate())
        assert identifier.tenant_id == admin.tenant_id


@pytest.mark.django_db
def test_attachment_without_file_is_error():
    admin = UserFactory(role="admin")
    animal = AnimalFactory(tenant=admin.tenant)
    resp = _client(admin).post(reverse("attachment_upload", args=[animal.pk]), {"description": "x"}, follow=True)
    assert _messages(resp)
    assert not Attachment.objects.exists()

    _client(admin).post(reverse("attachment_upload", args=[animal.pk]), {
        "description": "Ветпаспорт", "file": SimpleUploadedFile("scan.pdf", b"%PDF-1.4 test", "application/pdf"),
    })
    attachment = Attachment.objects.get(animal=animal)
    assert (attachment.description, attachment.uploaded_by_id, attachment.tenant_id) == (
        "Ветпаспорт", admin.pk, admin.tenant_id)


@pytest.mark.django_db
class TestUserAdminForms:
    def test_approve_with_unknown_role_is_rejected(self):
        admin = UserFactory(role="admin")
        pending = UserFactory(tenant=admin.tenant, is_active=False)
        resp = _client(admin).post(reverse("approve_user", args=[pending.pk]), {"role": "superuser"}, follow=True)
        pending.refresh_from_db()
        assert pending.is_active is False
        assert any("роль" in m.lower() for m in _messages(resp))

    def test_approve_with_valid_role(self):
        admin = UserFactory(role="admin")
        pending = UserFactory(tenant=admin.tenant, is_active=False)
        _client(admin).post(reverse("approve_user", args=[pending.pk]), {"role": "vet"})
        pending.refresh_from_db()
        assert (pending.is_active, pending.role) == (True, "vet")

    def test_create_user_with_bad_email_shows_error(self):
        admin = UserFactory(role="admin")
        resp = _client(admin).post(reverse("admin_user_create"), {
            "email": "not-an-email", "password": "Strong-Pass-2026", "role": "vet",
        }, follow=True)
        assert _messages(resp)
        assert not User.objects.filter(email="not-an-email").exists()

    def test_change_role_to_unassignable_role_is_rejected(self):
        admin = UserFactory(role="admin")
        vet = UserFactory(role="vet", tenant=admin.tenant)
        _client(admin).post(reverse("admin_user_update", args=[vet.pk]), {"action": "change_role",
                                                                          "role": "temp_admin"})
        vet.refresh_from_db()
        assert vet.role == "vet"
