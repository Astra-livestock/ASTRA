"""Audit logging helper для apps.cv_lab.

Используется вьюхами и сервисами для записи иммутабельных событий.
"""
from __future__ import annotations

from typing import Any

from ..models import LabAuditLog, LabSession


def record_audit(
    *,
    lab_session: LabSession | None,
    user,
    action: str,
    payload: dict[str, Any] | None = None,
) -> LabAuditLog:
    """Создаёт запись аудита. Никогда не падает на отсутствующих данных."""
    return LabAuditLog.objects.create(
        lab_session=lab_session,
        user=user if (user and getattr(user, "is_authenticated", False)) else None,
        action=action[:100],
        payload_json=payload or {},
    )
