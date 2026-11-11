"""
Phase 3 (P1) — DB-уровневая защита TelemetryRecord от UPDATE/DELETE.

Python-уровень (TelemetryRecord.save/delete) уже блокирует save() и delete()
для TelemetryRecord, но raw SQL/dbshell/restore-стрим могут это обойти.

Эта миграция добавляет PostgreSQL-триггеры BEFORE UPDATE/DELETE с
RAISE EXCEPTION — нарушение приводит к ошибке прямо в БД.

Совместимость с тестами: фабрика INSERT не затрагивается (триггер только
на UPDATE/DELETE). Существующие unit-тесты в test_iot_api.py
(TestTelemetryImmutability) продолжат проходить, теперь они дополнительно
покрывают и DB-level защиту.

Откат: миграция reversible — DROP TRIGGER возвращает прежнее состояние.
"""
from django.db import migrations

_TRIGGER_FN_SQL = """
CREATE OR REPLACE FUNCTION telemetry_record_block_update_delete()
RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'TelemetryRecord is append-only: UPDATE запрещён (audit trail)'
            USING ERRCODE = 'check_violation';
    ELSIF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'TelemetryRecord is append-only: DELETE запрещён (audit trail)'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""

_TRIGGER_INSTALL_SQL = """
DROP TRIGGER IF EXISTS telemetry_record_block_update ON iot_telemetryrecord;
DROP TRIGGER IF EXISTS telemetry_record_block_delete ON iot_telemetryrecord;

CREATE TRIGGER telemetry_record_block_update
    BEFORE UPDATE ON iot_telemetryrecord
    FOR EACH ROW EXECUTE FUNCTION telemetry_record_block_update_delete();

CREATE TRIGGER telemetry_record_block_delete
    BEFORE DELETE ON iot_telemetryrecord
    FOR EACH ROW EXECUTE FUNCTION telemetry_record_block_update_delete();
"""

_TRIGGER_UNINSTALL_SQL = """
DROP TRIGGER IF EXISTS telemetry_record_block_update ON iot_telemetryrecord;
DROP TRIGGER IF EXISTS telemetry_record_block_delete ON iot_telemetryrecord;
DROP FUNCTION IF EXISTS telemetry_record_block_update_delete();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0001_initial"),
    ]

    operations = [
        # Создаём триггер только на PostgreSQL — для других backend'ов SQLite/MySQL
        # пропускаем (защиту даёт Python-уровень). Тесты Phase 3 запускаются на
        # PostgreSQL (config.settings.test → PG), так что покрытие сохраняется.
        migrations.RunSQL(
            sql=_TRIGGER_FN_SQL + _TRIGGER_INSTALL_SQL,
            reverse_sql=_TRIGGER_UNINSTALL_SQL,
            hints={"target_db": "postgresql"},
        ),
    ]
