"""
Helpers для форматирования валюты, веса и даты согласно tenant.country_code.

Проект использует базовую Django i18n + USE_TZ=True. Этот модуль —
интерфейс для шаблонов и аналитики, чтобы цифры выводились в локальном
формате, не привязываясь к LANGUAGE_CODE (он у нас ru, но валюта зависит
от страны — Беларусь использует ru-BY с BYN, не RUB).
"""
from __future__ import annotations

from decimal import Decimal

from django.utils.translation import gettext

_CURRENCY_SYMBOL = {
    "RUB": "₽",  # ₽
    "KZT": "₸",  # ₸
    "BYN": "Br",
    "UZS": "сум",  # сум
    "KGS": "сом",  # сом
    "USD": "$",
    "EUR": "€",  # €
}

# Неразрывный пробел используется как разделитель разрядов (типографически
# корректно для русскоязычных локалей: 1 234 567,89 ₽). Перед символом
# валюты — обычный пробел, чтобы вывод можно было копировать в Excel-таблицы.
NBSP = " "


def format_currency(amount, currency: str = "RUB", *, decimals: int = 2) -> str:
    """
    Форматирует число как сумму с валютой: "12<NBSP>345,67 ₽".
    Поддерживает Decimal/float/int/str. Для None / некорректных значений → "—".
    """
    if amount is None or amount == "":
        return "—"  # —
    try:
        value = Decimal(str(amount))
    except Exception:  # noqa: BLE001
        return "—"

    quantized = value.quantize(Decimal(10) ** -decimals)
    sign = "-" if quantized < 0 else ""
    integer, _, frac = f"{abs(quantized):.{decimals}f}".partition(".")
    grouped: list[str] = []
    while integer:
        grouped.insert(0, integer[-3:])
        integer = integer[:-3]
    integer_str = NBSP.join(grouped)
    frac_str = f",{frac}" if frac else ""
    symbol = _CURRENCY_SYMBOL.get(currency.upper(), currency.upper())
    return f"{sign}{integer_str}{frac_str} {symbol}"


def format_weight(value, unit: str = "kg") -> str:
    """Форматирует массу с двумя знаками после точки и единицей."""
    if value is None or value == "":
        return "—"
    try:
        v = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return "—"
    return f"{v:.2f} {unit}"


def format_quantity(value, unit: str = "kg", *, decimals: int = 2) -> str:
    """Универсальный форматтер количества с единицей измерения."""
    if value is None or value == "":
        return "—"
    try:
        v = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return "—"
    return f"{v:.{decimals}f} {unit}"


def get_country_settings(tenant) -> dict:
    """
    Достать атрибуты локализации для tenant с безопасными defaults.
    Используется в analytics/finance шаблонах для подстановки валюты.
    """
    if tenant is None:
        return {
            "country_code": "RU",
            "currency": "RUB",
            "currency_symbol": _CURRENCY_SYMBOL["RUB"],
            "locale": "ru-RU",
            "weight_unit": "kg",
        }
    currency = getattr(tenant, "default_currency", None) or "RUB"
    return {
        "country_code": getattr(tenant, "country_code", None) or "RU",
        "currency": currency,
        "currency_symbol": _CURRENCY_SYMBOL.get(currency.upper(), currency),
        "locale": getattr(tenant, "locale", None) or "ru-RU",
        "weight_unit": getattr(tenant, "weight_unit", None) or "kg",
    }


def country_name(code: str) -> str:
    return {
        "RU": gettext("Россия"),
        "KZ": gettext("Казахстан"),
        "BY": gettext("Беларусь"),
        "UZ": gettext("Узбекистан"),
        "KG": gettext("Кыргызстан"),
    }.get((code or "").upper(), code)
