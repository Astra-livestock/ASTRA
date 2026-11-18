"""Перестроение GIN-индексов поиска животных после перехода на PostgreSQL 17.12.

PostgreSQL 17.12 исправляет ошибки, из-за которых GIN-индексы могли быть
построены неверно; разработчики PostgreSQL рекомендуют перестроить такие индексы.
REINDEX без CONCURRENTLY допустим внутри транзакции миграции, а таблица
животных в пилоте небольшая.

Rebuilds the animal search GIN indexes after the upgrade to PostgreSQL 17.12,
as recommended by the PostgreSQL release notes.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0010_species_breed_name_en")]

    operations = [
        migrations.RunSQL(
            "REINDEX INDEX animal_inv_trgm; REINDEX INDEX animal_name_trgm; REINDEX INDEX animal_rfid_trgm;",
            migrations.RunSQL.noop,
        ),
    ]
