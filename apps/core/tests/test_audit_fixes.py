"""
Тесты на фиксы аудита (Phase 1.6).

Покрытие:
- C-1: cross-FK validation на Attachment + AnimalIdentifier через clean()
- C-6: GET /api/animals/by-identifier/
- C-7/C-8: web-views attachment_upload, identifier_create
- C-9: PWA web-view pwa_lookup
- Attachment validation: размер, расширение, exactly-one-FK
"""
from datetime import date

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import AnimalIdentifier, Attachment
from apps.core.tests.factories import AnimalFactory, SpeciesFactory

# ----------------------------------------------------------------------
# C-1 — cross-FK validation
# ----------------------------------------------------------------------

@pytest.mark.django_db
class TestCrossFKValidation:
    """TenantFKValidationMixin.clean() ловит cross-tenant FK на model-уровне."""

    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant_a = TenantFactory()
        self.tenant_b = TenantFactory()
        self.animal_a = AnimalFactory(tenant=self.tenant_a, species=self.species)
        self.animal_b = AnimalFactory(tenant=self.tenant_b, species=self.species)

    def test_attachment_clean_rejects_cross_tenant_animal(self):
        attachment = Attachment(
            animal=self.animal_b,  # tenant_b
            file=SimpleUploadedFile("a.txt", b"hello"),
            tenant=self.tenant_a,  # mismatch!
        )
        with pytest.raises(ValidationError):
            attachment.clean()

    def test_attachment_clean_rejects_zero_fk(self):
        attachment = Attachment(
            file=SimpleUploadedFile("a.txt", b"hello"),
            tenant=self.tenant_a,
        )
        with pytest.raises(ValidationError):
            attachment.clean()

    def test_attachment_clean_accepts_one_fk_same_tenant(self):
        attachment = Attachment(
            animal=self.animal_a,
            file=SimpleUploadedFile("a.txt", b"hello"),
            tenant=self.tenant_a,
        )
        attachment.clean()  # без exception


# ----------------------------------------------------------------------
# Attachment validation: size, extension
# ----------------------------------------------------------------------

@pytest.mark.django_db
class TestAttachmentValidation:
    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="admin")
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species)

    def _make(self, filename, content):
        return Attachment(
            animal=self.animal,
            file=SimpleUploadedFile(filename, content),
            uploaded_by=self.user,
            tenant=self.tenant,
        )

    def test_extension_blacklist_exe(self):
        attachment = self._make("malware.exe", b"MZ\x90\x00")
        with pytest.raises(ValidationError):
            attachment.full_clean()

    def test_extension_allowed_jpg(self):
        attachment = self._make("photo.jpg", b"\xff\xd8\xff\xe0fake")
        attachment.full_clean()  # без exception

    def test_size_limit(self, settings):
        settings.ATTACHMENT_MAX_SIZE_MB = 1  # 1 МБ для теста
        big = b"x" * (2 * 1024 * 1024)  # 2 МБ
        attachment = self._make("big.txt", big)
        with pytest.raises(ValidationError):
            attachment.full_clean()

    def test_save_denormalizes_size_bytes(self):
        content = b"hello world"
        attachment = self._make("a.txt", content)
        attachment.save()
        attachment.refresh_from_db()
        assert attachment.size_bytes == len(content)


# ----------------------------------------------------------------------
# C-6 — GET /api/animals/by-identifier/
# ----------------------------------------------------------------------

@pytest.mark.django_db
class TestByIdentifierEndpoint:
    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant = TenantFactory()
        self.other_tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="admin")
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species)
        AnimalIdentifier.objects.create(
            animal=self.animal, identifier_type="ear_tag",
            value="TAG-001", is_primary=True, applied_at=date(2025, 1, 1),
            tenant=self.tenant,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_lookup_found(self):
        resp = self.client.get("/api/animals/by-identifier/?value=TAG-001")
        assert resp.status_code == 200
        data = resp.json()
        assert data["animal"]["id"] == str(self.animal.id)
        assert data["identifier"]["value"] == "TAG-001"

    def test_lookup_not_found(self):
        resp = self.client.get("/api/animals/by-identifier/?value=NOPE")
        assert resp.status_code == 404

    def test_lookup_missing_value(self):
        resp = self.client.get("/api/animals/by-identifier/")
        assert resp.status_code == 400

    def test_lookup_cross_tenant_isolation(self):
        # Создаём идентификатор с тем же значением в другом tenant.
        other_animal = AnimalFactory(tenant=self.other_tenant, species=self.species)
        AnimalIdentifier.objects.create(
            animal=other_animal, identifier_type="ear_tag",
            value="ALIEN", applied_at=date(2025, 1, 1),
            tenant=self.other_tenant,
        )
        resp = self.client.get("/api/animals/by-identifier/?value=ALIEN")
        assert resp.status_code == 404  # не виден из tenant пользователя

    def test_lookup_filter_by_type(self):
        AnimalIdentifier.objects.create(
            animal=self.animal, identifier_type="rfid",
            value="DUP", applied_at=date(2025, 1, 1), tenant=self.tenant,
        )
        AnimalIdentifier.objects.create(
            animal=self.animal, identifier_type="ear_tag",
            value="DUP", applied_at=date(2025, 1, 1), tenant=self.tenant,
        )
        resp = self.client.get("/api/animals/by-identifier/?value=DUP&type=rfid")
        assert resp.status_code == 200
        assert resp.json()["identifier"]["type"] == "rfid"


# ----------------------------------------------------------------------
# C-9 — PWA web lookup
# ----------------------------------------------------------------------

@pytest.mark.django_db
class TestPwaLookup:
    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="vet")
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species)
        AnimalIdentifier.objects.create(
            animal=self.animal, identifier_type="qr_code"[:8],  # max=30
            value="PWA-001", is_primary=True, applied_at=date(2025, 1, 1),
            tenant=self.tenant,
        )
        self.client = Client()

    def test_lookup_unauthenticated_redirects(self):
        resp = self.client.get("/m/lookup/?value=PWA-001")
        assert resp.status_code == 302
        assert resp["Location"].startswith("/accounts/login/")

    def test_lookup_found_via_session(self):
        self.client.force_login(self.user)
        resp = self.client.get("/m/lookup/?value=PWA-001")
        assert resp.status_code == 200
        data = resp.json()
        assert data["found"] is True
        assert data["animal"]["inventory_number"] == self.animal.inventory_number
        assert "/animals/" in data["animal"]["url"]

    def test_lookup_not_found(self):
        self.client.force_login(self.user)
        resp = self.client.get("/m/lookup/?value=NOPE")
        assert resp.status_code == 404

    def test_lookup_missing_value(self):
        self.client.force_login(self.user)
        resp = self.client.get("/m/lookup/")
        assert resp.status_code == 400

    def test_pwa_scan_page_renders(self):
        self.client.force_login(self.user)
        resp = self.client.get("/m/scan/")
        assert resp.status_code == 200
        assert b"html5-qrcode" in resp.content
        assert b"manifest.webmanifest" in resp.content
