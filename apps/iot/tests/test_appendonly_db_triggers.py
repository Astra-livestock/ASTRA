"""
Phase 3 (P1) — тесты DB-уровневых триггеров для TelemetryRecord.

Закрывает security finding S-4: предыдущий аудит выявил, что append-only
enforcement только Python-level. Эти тесты проверяют, что raw SQL (обход ORM)
тоже отвергается БД.

Skip на не-PostgreSQL backend'ах (триггер только в PG).
"""
from __future__ import annotations

import pytest
from django.db import connection, transaction

from apps.iot.tests.factories import TelemetryRecordFactory

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="Append-only DB-trigger создаётся только для PostgreSQL.",
    ),
]


class TestTelemetryRecordDBTriggers:
    def test_raw_sql_update_rejected(self):
        rec = TelemetryRecordFactory()
        with pytest.raises(Exception, match="append-only"):
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute(
                        "UPDATE iot_telemetryrecord SET value_text = 'tampered' WHERE id = %s",
                        [str(rec.id)],
                    )

    def test_raw_sql_delete_rejected(self):
        rec = TelemetryRecordFactory()
        with pytest.raises(Exception, match="append-only"):
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute(
                        "DELETE FROM iot_telemetryrecord WHERE id = %s",
                        [str(rec.id)],
                    )

    def test_orm_queryset_update_also_rejected(self):
        """
        ORM-level QuerySet.update() обходит save(), но триггер должен поймать.
        Это критично — в коде явно используется .filter(...).update(...) для
        обновления last_seen_at IoTDevice (НЕ TelemetryRecord), поэтому проверка
        что для TelemetryRecord QuerySet.update тоже блокируется.
        """
        from apps.iot.models import TelemetryRecord
        rec = TelemetryRecordFactory()
        with pytest.raises(Exception, match="append-only"):
            with transaction.atomic():
                TelemetryRecord.objects.filter(pk=rec.pk).update(value_text="tampered")

    def test_insert_still_works(self):
        """Триггер только на UPDATE/DELETE — INSERT'ы консьюмера не страдают."""
        rec = TelemetryRecordFactory()
        # Если бы триггер ловил INSERT, фабрика упала бы.
        assert rec.pk is not None
