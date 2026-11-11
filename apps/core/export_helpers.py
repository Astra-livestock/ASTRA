"""
CSV-выгрузка списков модулей (корма, финансы, выгрузки в гос-системы и др.).

    return csv_response(filename="feed_movements.csv", headers=[...], rows=(...))

UTF-8 с BOM и разделителем «;» — корректно открывается в Excel. Каждая ячейка
нейтрализуется от формул (CWE-1236) тем же правилом, что и выгрузка животных
(apps/core/exports.safe_cell).
"""
from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from decimal import Decimal

from django.http import HttpResponse

from .exports import safe_cell


def _stringify(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def csv_safe(value):
    return safe_cell(value) if isinstance(value, str) else value


def csv_response(*, filename: str, headers: list[str], rows: Iterable[Iterable]) -> HttpResponse:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([safe_cell(_stringify(cell)) for cell in row])
    response = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
