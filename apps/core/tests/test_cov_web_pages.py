"""
Веб-страницы учёта: реестр животных (фильтры, создание, правка, вложения,
идентификаторы), ветеринария и администрирование пользователей и хозяйства.
"""
from datetime import date
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Animal, AnimalIdentifier, Attachment
from apps.core.tests.factories import AnimalFactory, BreedFactory, HousingGroupFactory
from apps.veterinary.models import VetDrug, VeterinaryAction, VetSchedule

TODAY = date.today().isoformat()
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
       b"\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND"
       b"\xaeB`\x82")


@pytest.fixture
def tenant(db):
    return TenantFactory(species_modules=["species_mrs", "species_cattle_dairy"])


@pytest.fixture
def admin(client, tenant):
    user = UserFactory(role="admin", tenant=tenant)
    client.force_login(user)
    return user


@pytest.fixture
def animal(tenant):
    return AnimalFactory(tenant=tenant)


@pytest.mark.django_db
class TestAnimalPages:
    def test_list_filters(self, client, admin, animal):
        url = reverse("animal_list")
        resp = client.get(url, {"species": animal.species_id, "status": animal.status,
                                "group": animal.current_group_id or "", "q": animal.inventory_number})
        assert animal in list(resp.context["animals"])

    def test_list_without_tenant(self, client, db):
        client.force_login(UserFactory(role="admin", tenant=None))
        assert list(client.get(reverse("animal_list")).context["animals"]) == []
        assert client.get(reverse("animal_autocomplete"), {"q": "x"}).json() == {"results": []}

    def test_create_and_edit(self, client, admin, tenant):
        group = HousingGroupFactory(tenant=tenant)
        breed = BreedFactory(species=group.species)
        data = {"inventory_number": "INV-900", "name": "Звезда", "species": group.species_id,
                "breed": breed.pk, "sex": "female", "date_of_birth": "2024-01-01",
                "current_group": group.pk, "status": "active"}
        assert client.get(reverse("animal_create")).status_code == 200
        resp = client.post(reverse("animal_create"), data)
        animal = Animal.objects.get(inventory_number="INV-900")
        assert resp.status_code == 302
        edit = reverse("animal_edit", args=[animal.pk])
        assert client.get(edit).status_code == 200
        client.post(edit, {**data, "name": "Звёздочка"})
        animal.refresh_from_db()
        assert animal.name == "Звёздочка"

    def test_attachment_upload_and_delete(self, client, admin, animal):
        url = reverse("attachment_upload", args=[animal.pk])
        client.post(url, {"file": SimpleUploadedFile("a.png", PNG, content_type="image/png"),
                          "description": "фото"})
        att = Attachment.objects.get(animal=animal)
        assert client.get(reverse("attachment_delete", args=[att.pk])).status_code == 302
        client.post(reverse("attachment_delete", args=[att.pk]))
        assert not Attachment.objects.filter(pk=att.pk).exists()

    def test_attachment_clean_error(self, client, admin, animal):
        url = reverse("attachment_upload", args=[animal.pk])
        with mock.patch.object(Attachment, "full_clean", side_effect=[None, ValidationError("плохо")]):
            client.post(url, {"file": SimpleUploadedFile("a.png", PNG, content_type="image/png")})
        with mock.patch.object(Attachment, "full_clean",
                               side_effect=[None, ValidationError({"file": ["плохо"]})]):
            client.post(url, {"file": SimpleUploadedFile("a.png", PNG, content_type="image/png")})
        assert not Attachment.objects.exists()

    def test_group_filter_and_vet_attachment_delete(self, client, admin, tenant):
        group = HousingGroupFactory(tenant=tenant)
        animal = AnimalFactory(tenant=tenant, current_group=group, species=group.species)
        resp = client.get(reverse("animal_list"), {"group": group.pk})
        assert list(resp.context["animals"]) == [animal]
        action = VeterinaryAction.objects.create(tenant=tenant, animal=animal, event_date=date.today(),
                                                 action_type="treatment")
        att = Attachment(tenant=tenant, vet_action=action)
        att.file.save("x.png", SimpleUploadedFile("x.png", PNG), save=False)
        Attachment.objects.bulk_create([att])
        resp = client.post(reverse("attachment_delete", args=[att.pk]))
        assert resp["Location"] == reverse("animal_list")

    def test_identifier_create_and_deactivate(self, client, admin, animal):
        url = reverse("identifier_create", args=[animal.pk])
        client.post(url, {"identifier_type": "ear_tag", "value": "RU-1", "is_primary": "on"})
        ident = AnimalIdentifier.objects.get(animal=animal, value="RU-1")
        with mock.patch.object(AnimalIdentifier, "full_clean", side_effect=[None, ValidationError("нет")]):
            client.post(url, {"identifier_type": "ear_tag", "value": "RU-2"})
        with mock.patch.object(AnimalIdentifier, "full_clean",
                               side_effect=[None, ValidationError({"value": ["нет"]})]):
            client.post(url, {"identifier_type": "ear_tag", "value": "RU-3"})
        assert AnimalIdentifier.objects.filter(animal=animal).count() == 1
        client.post(reverse("identifier_deactivate", args=[ident.pk]))
        ident.refresh_from_db()
        assert not ident.is_active and ident.removed_at == date.today()


@pytest.mark.django_db
class TestVetPages:
    def test_actions_drugs_schedule(self, client, admin, tenant, animal):
        assert client.get(reverse("vet_action_create")).status_code == 200
        client.post(reverse("drug_create"), {"name": "Пенициллин", "withdrawal_period_meat_days": 7,
                                             "withdrawal_period_milk_days": 3})
        drug = VetDrug.objects.get(tenant=tenant)
        assert client.get(reverse("drug_create")).status_code == 200
        assert client.get(reverse("drug_list")).status_code == 200

        client.post(reverse("vet_action_create"), {
            "animal": animal.pk, "event_date": TODAY, "action_type": "treatment", "drug": drug.pk,
            "dose": "2 мл"})
        action = VeterinaryAction.objects.get(tenant=tenant)
        resp = client.get(reverse("vet_action_list"), {"action_type": "treatment", "animal": animal.pk})
        assert action in list(resp.context["actions"])
        assert client.get(reverse("vet_action_detail", args=[action.pk])).status_code == 200

        assert client.get(reverse("schedule_create"), {"animal": str(animal.pk)}).status_code == 200
        assert client.get(reverse("schedule_create"), {"animal": "bad"}).status_code == 200
        client.post(reverse("schedule_create"), {
            "animal": animal.pk, "action_type": "vaccination", "scheduled_date": TODAY})
        assert VetSchedule.objects.filter(tenant=tenant).exists()
        assert client.get(reverse("schedule_list"), {"status": "planned"}).status_code == 200

    def test_correction_chain_on_detail(self, client, admin, tenant, animal):
        original = VeterinaryAction.objects.create(
            tenant=tenant, animal=animal, event_date=date.today(), action_type="treatment",
            recorded_by=admin)
        from rest_framework.test import APIClient
        api = APIClient()
        api.force_authenticate(admin)
        resp = api.post(f"/api/vet-actions/{original.id}/correct/",
                        {"dose": "5 мл", "reason_code": "wrong_dose"}, format="json")
        assert resp.status_code == 201
        correction = VeterinaryAction.objects.get(pk=resp.json()["id"])
        assert client.get(reverse("vet_action_detail", args=[correction.pk])).status_code == 200
        assert client.get(reverse("vet_action_detail", args=[original.pk])).status_code == 200

    def test_chain_ignores_foreign_parent(self, client, admin, tenant, animal):
        other = TenantFactory()
        foreign = VeterinaryAction.objects.create(tenant=other, animal=AnimalFactory(tenant=other),
                                                  event_date=date.today(), action_type="treatment")
        own = VeterinaryAction.objects.create(tenant=tenant, animal=animal, event_date=date.today(),
                                              action_type="treatment")
        VeterinaryAction.objects.filter(pk=own.pk).update(correction_of=foreign)
        assert client.get(reverse("vet_action_detail", args=[own.pk])).status_code == 200

    def test_drug_list_without_tenant(self, client, db):
        client.force_login(UserFactory(role="admin", tenant=None))
        assert list(client.get(reverse("drug_list")).context["drugs"]) == []


@pytest.mark.django_db
class TestAccountPages:
    def test_register_pages(self, client, admin):
        assert client.get(reverse("web_register")).status_code == 302  # уже вошёл
        client.logout()
        assert client.get(reverse("register_pending")).status_code == 200
        assert client.get(reverse("web_register")).status_code in (200, 403)

    def test_approve_requires_post(self, client, admin, tenant):
        pending = UserFactory(role="viewer", tenant=tenant, is_active=False)
        assert client.get(reverse("approve_user", args=[pending.pk])).status_code == 302

    def test_reject_pending_user(self, client, admin, tenant):
        pending = UserFactory(role="viewer", tenant=tenant, is_active=False)
        url = reverse("reject_user", args=[pending.pk])
        assert client.get(url).status_code == 302
        client.post(url)
        assert not User.objects.filter(pk=pending.pk).exists()

    def test_admin_user_lifecycle(self, client, admin, tenant):
        client.post(reverse("admin_user_create"), {
            "email": "new@example.test", "role": "viewer", "password": "Very-Strong-Pass-2026"})
        user = User.objects.get(email="new@example.test")
        update = reverse("admin_user_update", args=[user.pk])
        client.post(update, {"action": "change_role", "role": "vet"})
        client.post(update, {"action": "change_role", "role": "vet"})  # без изменений
        client.post(update, {"action": "deactivate"})
        user.refresh_from_db()
        assert user.role == "vet" and not user.is_active
        client.post(update, {"action": "activate"})
        user.refresh_from_db()
        assert user.is_active

    def test_tenant_settings(self, client, admin, tenant):
        url = reverse("admin_settings")
        client.post(url, {"name": "Новое имя", "maintenance_mode": ""})
        tenant.refresh_from_db()
        assert tenant.name == "Новое имя"
        client.post(url, {"name": ""})  # ошибка формы
        tenant.refresh_from_db()
        assert tenant.name == "Новое имя"

    def test_notification_failures_are_logged(self, client, admin, tenant):
        pending = UserFactory(role="viewer", tenant=tenant, is_active=False)
        with mock.patch("apps.notifications.models.Notification.objects.create",
                        side_effect=RuntimeError("db down")):
            client.post(reverse("approve_user", args=[pending.pk]), {"role": "viewer"})
            client.logout()
            client.post(reverse("web_register"), {
                "last_name": "Иванов", "first_name": "Пётр", "email": "reg@example.test",
                "password1": "Very-Strong-Pass-2026", "password2": "Very-Strong-Pass-2026"})
        pending.refresh_from_db()
        assert pending.is_active
