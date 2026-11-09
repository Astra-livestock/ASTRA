"""
Тесты кэша справочников Цербера.

Покрытие:
    - refresh_dictionary(mock) upsert'ит записи и помечает пропавшие неактивными
    - resolve_guid возвращает GUID для активного кода
    - validate_code отсутствующего кода возвращает None
    - management-команда refresh_vetis_dictionaries работает end-to-end
    - _resolve_dict в маппере: пустой кэш → passthrough без ошибки;
      наполненный кэш без записи → ValueError (→ DEAD_LETTER в processor)
"""
from io import StringIO

import pytest
from django.core.management import call_command

from apps.integration.dictionaries import (
    MockDictionaryServiceClient,
    refresh_all_dictionaries,
    refresh_dictionary,
    resolve_guid,
    validate_code,
)
from apps.integration.dictionaries.service import DictionaryEntry
from apps.integration.models import VetisDictionaryEntry


@pytest.mark.django_db
class TestRefreshDictionary:
    def test_refresh_inserts_all_entries(self):
        result = refresh_dictionary("species", client=MockDictionaryServiceClient())
        assert result.fetched == 4
        assert result.created == 4
        assert result.updated == 0
        assert VetisDictionaryEntry.objects.filter(dict_name="species").count() == 4

    def test_refresh_is_idempotent(self):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        result2 = refresh_dictionary("species", client=MockDictionaryServiceClient())
        assert result2.created == 0
        assert result2.updated == 4

    def test_refresh_deactivates_missing_entries(self):
        # Наполняем справочник одной "лишней" записью, которую mock не вернёт
        VetisDictionaryEntry.objects.create(
            dict_name="species", guid="sp-obsolete", code="dino", name="Динозавр",
        )
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        obsolete = VetisDictionaryEntry.objects.get(guid="sp-obsolete")
        assert obsolete.is_active is False

    def test_refresh_updates_changed_name(self):
        VetisDictionaryEntry.objects.create(
            dict_name="species", guid="sp-cattle-guid", code="cattle", name="СТАРОЕ",
        )
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        updated = VetisDictionaryEntry.objects.get(guid="sp-cattle-guid")
        assert updated.name == "КРС"


@pytest.mark.django_db
class TestRefreshAll:
    def test_refresh_all_covers_every_dict_name(self):
        results = refresh_all_dictionaries(client=MockDictionaryServiceClient())
        fetched_dicts = {r.dict_name for r in results}
        expected = {v for v, _ in VetisDictionaryEntry.DictName.choices}
        assert fetched_dicts == expected


@pytest.mark.django_db
class TestValidateCode:
    def test_resolve_guid_returns_guid_for_active_code(self):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        assert resolve_guid("species", "cattle") == "sp-cattle-guid"

    def test_validate_code_returns_none_for_unknown_code(self):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        assert validate_code("species", "unicorn") is None

    def test_validate_code_ignores_inactive(self):
        VetisDictionaryEntry.objects.create(
            dict_name="species", guid="g", code="zebra", name="Зебра", is_active=False,
        )
        assert validate_code("species", "zebra") is None

    def test_empty_code_returns_none(self):
        assert validate_code("species", "") is None
        assert resolve_guid("species", "") is None


@pytest.mark.django_db
class TestManagementCommand:
    def test_refresh_all_via_command(self):
        out = StringIO()
        call_command("refresh_vetis_dictionaries", stdout=out)
        output = out.getvalue()
        assert "species" in output
        assert "Готово" in output
        assert VetisDictionaryEntry.objects.filter(dict_name="species").count() > 0

    def test_refresh_single_dict_via_command(self):
        out = StringIO()
        call_command("refresh_vetis_dictionaries", "--dict", "breed", stdout=out)
        # только 'breed' должен быть затронут
        assert VetisDictionaryEntry.objects.filter(dict_name="breed").count() > 0
        assert VetisDictionaryEntry.objects.filter(dict_name="species").count() == 0


@pytest.mark.django_db
class TestMapperValidation:
    """_resolve_dict в apps.integration.operations.herriot."""

    def test_empty_cache_passthrough(self, tenant):
        """Без загруженного кэша код пробрасывается как есть (dev-friendly)."""
        from apps.integration.operations.herriot import _build_register_animal
        xml = _build_register_animal({
            "animal_id": "a-1",
            "species_code": "sheep",
            "sex": "male",
            "date_of_birth": "2025-01-01",
        })
        assert "sheep" in xml

    def test_populated_cache_replaces_code_with_guid(self, tenant):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        from apps.integration.operations.herriot import _build_register_animal
        xml = _build_register_animal({
            "animal_id": "a-1",
            "species_code": "sheep",
            "sex": "male",
            "date_of_birth": "2025-01-01",
        })
        assert "sp-sheep-guid" in xml

    def test_populated_cache_unknown_code_raises(self, tenant):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        from apps.integration.operations.herriot import _build_register_animal
        with pytest.raises(ValueError, match="не найден"):
            _build_register_animal({
                "animal_id": "a-1",
                "species_code": "unicorn",
                "sex": "male",
                "date_of_birth": "2025-01-01",
            })

    def test_explicit_guid_bypasses_cache(self, tenant):
        refresh_dictionary("species", client=MockDictionaryServiceClient())
        from apps.integration.operations.herriot import _build_register_animal
        xml = _build_register_animal({
            "animal_id": "a-1",
            "species_guid": "explicit-guid-xyz",
            "species_code": "unicorn",  # неверный код игнорируется, GUID выше приоритетом
            "sex": "male",
            "date_of_birth": "2025-01-01",
        })
        assert "explicit-guid-xyz" in xml


@pytest.fixture
def tenant(db):
    from apps.accounts.tests.factories import TenantFactory
    return TenantFactory()
