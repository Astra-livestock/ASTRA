# Phase 5 — bootstrap CountryProfile для 5 стран СНГ.
from django.db import migrations

COUNTRIES = [
    {
        "code": "RU", "name_ru": "Россия", "currency_code": "RUB", "currency_symbol": "₽",
        "currency_decimals": 2, "locale": "ru-RU", "weight_unit": "kg", "distance_unit": "km",
        "date_format": "%d.%m.%Y", "gov_system": "vetis",
        "gov_system_url": "https://help.vetrf.ru/wiki/Herriot:Services:v1.0",
        "identifier_length": 14, "timezone": "Asia/Yekaterinburg",
    },
    {
        "code": "KZ", "name_ru": "Казахстан", "currency_code": "KZT", "currency_symbol": "₸",
        "currency_decimals": 2, "locale": "ru-KZ", "weight_unit": "kg", "distance_unit": "km",
        "date_format": "%d.%m.%Y", "gov_system": "isj_kz",
        "gov_system_url": "https://gosagro.kz/",
        "identifier_length": 11, "timezone": "Asia/Almaty",
    },
    {
        "code": "BY", "name_ru": "Беларусь", "currency_code": "BYN", "currency_symbol": "Br",
        "currency_decimals": 2, "locale": "ru-BY", "weight_unit": "kg", "distance_unit": "km",
        "date_format": "%d.%m.%Y", "gov_system": "ais_by",
        "gov_system_url": "https://mshp.gov.by/",
        "identifier_length": 11, "timezone": "Europe/Minsk",
    },
    {
        "code": "UZ", "name_ru": "Узбекистан", "currency_code": "UZS", "currency_symbol": "сум",
        "currency_decimals": 2, "locale": "ru-UZ", "weight_unit": "kg", "distance_unit": "km",
        "date_format": "%d.%m.%Y", "gov_system": "uzagro",
        "gov_system_url": "https://agro.uz/",
        "identifier_length": 0, "timezone": "Asia/Tashkent",
    },
    {
        "code": "KG", "name_ru": "Кыргызстан", "currency_code": "KGS", "currency_symbol": "сом",
        "currency_decimals": 2, "locale": "ru-KG", "weight_unit": "kg", "distance_unit": "km",
        "date_format": "%d.%m.%Y", "gov_system": "agrokg",
        "gov_system_url": "https://agro.gov.kg/",
        "identifier_length": 0, "timezone": "Asia/Bishkek",
    },
]


def create_profiles(apps, schema_editor):
    CountryProfile = apps.get_model("cis", "CountryProfile")
    for c in COUNTRIES:
        CountryProfile.objects.update_or_create(code=c["code"], defaults=c)


def remove_profiles(apps, schema_editor):
    CountryProfile = apps.get_model("cis", "CountryProfile")
    CountryProfile.objects.filter(code__in=[c["code"] for c in COUNTRIES]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("cis", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_profiles, reverse_code=remove_profiles),
    ]
