"""Тесты локализационных helper'ов."""
from decimal import Decimal

from apps.cis.locale_helpers import (
    country_name,
    format_currency,
    format_quantity,
    format_weight,
    get_country_settings,
)

# NBSP (\xa0) — типографически корректный разделитель разрядов и
# отступ перед валютой/единицей для всех русскоязычных локалей СНГ.
NBSP = "\xa0"


class TestFormatters:
    def test_currency_rub(self):
        # Группировка через NBSP, разделитель копеек — запятая, символ валюты
        # отделён обычным пробелом (см. реализацию locale_helpers.format_currency).
        assert format_currency(1234.56, "RUB") == f"1{NBSP}234,56 ₽"

    def test_currency_kzt(self):
        assert format_currency(1234.5, "KZT") == f"1{NBSP}234,50 ₸"

    def test_currency_byn(self):
        assert format_currency(99.9, "BYN") == "99,90 Br"

    def test_currency_decimal_input(self):
        assert format_currency(Decimal("1500.00"), "RUB").endswith("₽")

    def test_currency_none(self):
        assert format_currency(None) == "—"

    def test_currency_negative(self):
        assert format_currency(-12.34, "RUB").startswith("-")

    def test_weight_kg(self):
        # format_weight использует обычный пробел, не NBSP, — мы намеренно
        # оставляем единицу через ASCII-пробел в этой функции, чтобы её
        # вывод можно было копировать в Excel-таблицы без потери разделителя.
        assert format_weight(123.456) == "123.46 kg"

    def test_quantity_two_decimals(self):
        assert format_quantity("12.345", "л") == "12.34 л"


class TestCountryName:
    def test_known(self):
        assert country_name("RU") == "Россия"
        assert country_name("KZ") == "Казахстан"
        assert country_name("BY") == "Беларусь"

    def test_unknown_returns_input(self):
        assert country_name("ZZ") == "ZZ"


class TestCountrySettings:
    def test_no_tenant_returns_safe_defaults(self):
        s = get_country_settings(None)
        assert s["country_code"] == "RU"
        assert s["currency"] == "RUB"

    def test_tenant_currency_propagates(self):
        class _T:
            country_code = "KZ"
            default_currency = "KZT"
            locale = "ru-KZ"
            weight_unit = "kg"
        s = get_country_settings(_T())
        assert s["currency"] == "KZT"
        assert s["currency_symbol"] == "₸"
        assert s["country_code"] == "KZ"
