"""Английский демо-стенд: seed_test_data --language en не оставляет русского текста."""
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import translation

from apps.accounts.management.commands._demo_english import leftovers, translate_text
from apps.accounts.models import Tenant
from apps.core.models import Animal, Species
from apps.notifications.models import Notification


def _seed(*args):
    out = StringIO()
    call_command("seed_test_data", *args, stdout=out)
    return out.getvalue()


def test_translate_text():
    assert translate_text("") == ""
    assert translate_text("INV-001") == "INV-001"
    assert translate_text("Овцы — Секция А-1") == "Sheep — Section A-1"
    assert translate_text("Кормление: Откорм МРС, зима") == "Кормление: Sheep fattening, winter"


@pytest.mark.django_db
class TestEnglishDemo:
    def test_no_cyrillic_left(self, settings):
        settings.DEBUG = True
        out = _seed("--language", "en")
        assert "Не переведено" not in out
        tenant = Tenant.objects.get()
        assert tenant.name == "Pilot Farm"
        assert leftovers(tenant) == []
        assert Animal.objects.filter(tenant=tenant, name="Brutus").exists()

    def test_reference_data_and_notifications_are_bilingual(self, settings):
        settings.DEBUG = True
        _seed()
        sheep = Species.objects.get(code="sheep")
        assert sheep.name == "МРС" and sheep.name_en == "Sheep and goats"
        note = Notification.objects.filter(notification_type="weight_alert").first()
        with translation.override("en"):
            assert sheep.label == "Sheep and goats"
            assert note.display_title == "Weight deviation"
        with translation.override("ru"):
            assert sheep.label == "МРС"
            assert note.display_title == "Отклонение веса"

    def test_language_from_environment(self, settings, monkeypatch):
        settings.DEBUG = True
        monkeypatch.setenv("DEMO_LANGUAGE", "en")
        _seed()
        assert Tenant.objects.get().name == "Pilot Farm"
