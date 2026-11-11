"""
Фабрика адаптеров. Принимает ISO-код страны и возвращает готовый экземпляр.

Шесть стран СНГ: РФ, КЗ, БР, УЗ, КГ, и заглушка для остального.
Для неизвестного country_code возвращаем GenericExportAdapter — это
гарантирует, что система не падает при появлении нового tenant'а.
"""
from __future__ import annotations

from apps.cis.adapters.base import StateSystemAdapter
from apps.cis.adapters.belarus import BelarusAdapter
from apps.cis.adapters.generic import GenericExportAdapter
from apps.cis.adapters.kazakhstan import KazakhstanAdapter
from apps.cis.adapters.russia import RussiaAdapter

_REGISTRY: dict[str, StateSystemAdapter] = {
    "RU": RussiaAdapter(),
    "KZ": KazakhstanAdapter(),
    "BY": BelarusAdapter(),
    "UZ": GenericExportAdapter(country_code="UZ", gov_system="uzagro"),
    "KG": GenericExportAdapter(country_code="KG", gov_system="agrokg"),
}


def get_adapter(country_code: str) -> StateSystemAdapter:
    """
    Получить адаптер по country_code. Code-case insensitive.
    Никогда не выбрасывает: для неизвестной страны → GenericExportAdapter.
    """
    code = (country_code or "").upper()
    adapter = _REGISTRY.get(code)
    if adapter is None:
        return GenericExportAdapter(country_code=code or "??", gov_system="generic")
    return adapter


def list_adapters() -> list[StateSystemAdapter]:
    """Список всех зарегистрированных адаптеров (для дашборда / health-check)."""
    return list(_REGISTRY.values())
