"""
Тесты адаптеров СНГ — фабрика, capabilities, build_animal_registry.
"""
import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.cis.adapters import get_adapter
from apps.cis.adapters.belarus import BelarusAdapter
from apps.cis.adapters.generic import GenericExportAdapter
from apps.cis.adapters.kazakhstan import KazakhstanAdapter
from apps.cis.adapters.russia import RussiaAdapter
from apps.core.tests.factories import AnimalFactory


@pytest.mark.django_db
class TestAdapterFactory:
    def test_returns_specific_adapter_for_known_country(self):
        assert isinstance(get_adapter("RU"), RussiaAdapter)
        assert isinstance(get_adapter("KZ"), KazakhstanAdapter)
        assert isinstance(get_adapter("BY"), BelarusAdapter)

    def test_lowercase_country_code_works(self):
        # Документированный контракт — не падать на любом регистре
        assert isinstance(get_adapter("ru"), RussiaAdapter)
        assert isinstance(get_adapter("kz"), KazakhstanAdapter)

    def test_unknown_country_falls_back_to_generic(self):
        adapter = get_adapter("ZZ")
        assert isinstance(adapter, GenericExportAdapter)
        assert adapter.country_code == "ZZ"

    def test_empty_country_does_not_crash(self):
        adapter = get_adapter("")
        assert isinstance(adapter, GenericExportAdapter)

    def test_russia_realtime(self):
        # РФ — единственный адаптер, у которого есть real-time SOAP-канал.
        assert get_adapter("RU").capabilities.realtime_api is True

    def test_kz_by_are_file_export_only(self):
        for code in ("KZ", "BY"):
            assert get_adapter(code).capabilities.realtime_api is False
            assert get_adapter(code).capabilities.requires_manual_submission is True


@pytest.mark.django_db
class TestBuildAnimalRegistry:
    def test_kz_payload_does_not_leak_iin_bin(self):
        tenant = TenantFactory(country_code="KZ")
        AnimalFactory(tenant=tenant, inventory_number="A-001")

        adapter = get_adapter("KZ")
        payload = adapter.build_animal_registry(tenant=tenant)

        # КЗ-выгрузка должна оставлять колонку owner_iin_bin пустой:
        # ИИН/БИН — ПДн, заполняется оператором при подаче.
        assert "owner_iin_bin" in payload.headers
        idx = payload.headers.index("owner_iin_bin")
        assert all(row[idx] == "" for row in payload.rows)

    def test_by_payload_does_not_leak_unp(self):
        tenant = TenantFactory(country_code="BY")
        AnimalFactory(tenant=tenant)

        adapter = get_adapter("BY")
        payload = adapter.build_animal_registry(tenant=tenant)

        assert "owner_unp" in payload.headers
        idx = payload.headers.index("owner_unp")
        assert all(row[idx] == "" for row in payload.rows)

    def test_payload_metadata_includes_country(self):
        tenant = TenantFactory(country_code="KZ")
        adapter = get_adapter("KZ")
        payload = adapter.build_animal_registry(tenant=tenant)
        assert payload.metadata["country"] == "KZ"
        assert payload.metadata["gov_system"] == "isj_kz"
