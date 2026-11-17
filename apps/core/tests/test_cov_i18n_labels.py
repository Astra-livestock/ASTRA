"""Двуязычные подписи: язык пользователя, даты, конфликты сверки, напоминания, импорт, демо-стенд."""
from datetime import UTC, date, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from apps.accounts.management.commands._demo_english import leftovers
from apps.accounts.models import Tenant
from apps.accounts.tests.factories import UserFactory
from apps.core.i18n import short_date, short_datetime
from apps.core.models import Breed, Species
from apps.integration.models import SyncConflictLog
from apps.notifications.models import Notification, NotificationRule
from apps.notifications.tasks import send_overdue_vet_reminders
from apps.veterinary.models import VetSchedule


def test_short_date_and_datetime():
    assert short_date(None) == "—"
    assert short_datetime(None) == "—"
    with translation.override("ru"):
        assert short_date(date(2026, 3, 5)) == "05.03.2026"
        assert short_datetime(datetime(2026, 3, 5, 7, 8)) == "05.03.2026 07:08"
    with translation.override("en"):
        assert short_date(date(2026, 3, 5)) == "5 Mar 2026"
        aware = datetime(2026, 3, 5, 7, 8, tzinfo=UTC)
        assert short_datetime(aware).endswith(f"{timezone.localtime(aware):%H:%M}")


@pytest.mark.django_db
class TestUserLanguage:
    def test_switch_is_saved_to_profile(self, client):
        user = UserFactory(role="admin", language="ru")
        client.force_login(user)
        client.cookies["django_language"] = "en"
        assert client.get(reverse("dashboard")).status_code == 200
        user.refresh_from_db()
        assert user.language == "en"

    def test_language_restored_on_new_device(self, client):
        user = UserFactory(role="admin", language="en")
        client.force_login(user)
        resp = client.get(reverse("dashboard"))
        assert resp.cookies["django_language"].value == "en"
        assert resp.headers["Content-Language"] == "en"
        assert "Dashboard" in resp.content.decode()

    def test_api_does_not_touch_profile(self, client):
        user = UserFactory(role="admin", language="ru")
        client.force_login(user)
        client.cookies["django_language"] = "en"
        client.get("/api/auth/me/")
        user.refresh_from_db()
        assert user.language == "ru"


@pytest.mark.django_db
class TestConflictLabels:
    def _conflict(self, **kw):
        tenant = Tenant.objects.create(name="Conflicts")
        data = {"tenant": tenant, "entity_type": "animal", "entity_id": "00000000-0000-0000-0000-000000000001",
                "field": "status", "local_value": "active", "remote_value": "culled"}
        data.update(kw)
        return SyncConflictLog.objects.create(**data)

    def test_animal_field_and_choice_labels(self):
        conflict = self._conflict()
        with translation.override("en"):
            assert conflict.entity_label == "Animal"
            assert conflict.field_label == "Status"
            assert conflict.local_display == "Active"
            assert conflict.remote_display == "Culled"

    def test_unknown_field_and_other_entities_shown_as_is(self):
        assert self._conflict(field="no_such_field").field_label == "no_such_field"
        other = self._conflict(entity_type="breed", field="name", local_value={"a": 1})
        assert other.field_label == "name"
        assert other.local_display == {"a": 1}
        assert self._conflict(entity_type="custom").entity_label == "custom"


@pytest.mark.django_db
def test_overdue_reminder_is_bilingual():
    vet = UserFactory(role="vet")
    NotificationRule.objects.create(tenant=vet.tenant, event_type="vet_overdue", target_roles=["vet"])
    for days in range(6):
        VetSchedule.objects.create(action_type="vaccination", tenant=vet.tenant, created_by=vet,
                                   scheduled_date=timezone.localdate() - timedelta(days=days + 1))
    send_overdue_vet_reminders()
    note = Notification.objects.get(user=vet, notification_type="vet_overdue")
    assert note.title == "Просрочено ветеринарных процедур: 6"
    assert "… и ещё 1" in note.message and "«Ветеринария»" in note.message
    assert note.title_en == "Overdue veterinary procedures: 6"
    assert "… and 1 more" in note.message_en and "—" in note.message_en


@pytest.mark.django_db
def test_import_finds_species_by_english_name():
    from apps.core.importers import RawAnimal, import_rows

    tenant = Tenant.objects.create(name="Import EN", species_modules=["species_mrs"])
    Species.objects.create(code="sheep", name="МРС", name_en="Sheep and goats")
    row = RawAnimal(row=2, inventory_number="EN-1", name="Dolly", species="Sheep and goats",
                    breed="Romanov", sex="female", date_of_birth="2024-01-02")
    assert import_rows([row], tenant) == (1, [])


@pytest.mark.django_db
class TestDemoReferenceNames:
    def test_existing_reference_data_gets_english_names(self, settings):
        settings.DEBUG = True
        sheep = Species.objects.create(code="sheep", name="МРС")
        Breed.objects.create(species=sheep, name="Романовская")
        call_command("seed_test_data", stdout=StringIO())
        sheep.refresh_from_db()
        assert sheep.name_en == "Sheep and goats"
        assert Breed.objects.get(species=sheep, name="Романовская").name_en == "Romanov"

    def test_untranslated_leftovers_are_reported(self, settings, monkeypatch):
        settings.DEBUG = True
        monkeypatch.setattr("apps.accounts.management.commands.seed_test_data.leftovers",
                            lambda tenant: ["Animal.name: Зорька"])
        out = StringIO()
        call_command("seed_test_data", "--language", "en", stdout=out)
        assert "Не переведено: Animal.name: Зорька" in out.getvalue()

    def test_leftovers_lists_cyrillic_values(self):
        tenant = Tenant.objects.create(name="Ферма")
        assert any(item.startswith("Tenant.name: Ферма") for item in leftovers(tenant))


@pytest.mark.django_db
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_language_switcher_names_languages_in_themselves(client, lang):
    """Подсказки кнопок RU/EN — «Русский» и «English» при любом языке интерфейса."""
    client.cookies["django_language"] = lang
    body = client.get("/accounts/login/").content.decode()
    assert 'title="Русский"' in body
    assert 'title="English"' in body
