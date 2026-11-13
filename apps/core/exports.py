"""
Экспорт поголовья: CSV, XLSX, СЕЛЭКС.

* Защита от формульной инъекции (.full-review M-4, CWE-1236): значение,
  начинающееся с = + - @ (или табуляции/перевода строки), Excel выполнил бы
  как формулу, например =HYPERLINK(...) из клички животного. Такие ячейки
  получают префикс «'» — Excel показывает их как текст.
* CSV и СЕЛЭКС отдаются потоком, XLSX собирается в режиме write_only —
  память не растёт с размером стада (P-M4).
"""
from __future__ import annotations

import csv
import io

from django.http import HttpResponse, StreamingHttpResponse
from django.utils.translation import gettext

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

ANIMAL_HEADERS = [
    "inventory_number", "name", "species", "breed", "sex",
    "date_of_birth", "status", "group", "last_weight", "rfid_tag",
]

SELEKS_HEADERS = [
    "ИНВНОМЕР", "КЛИЧКА", "ВИД", "ПОРОДА", "ПОЛ",
    "ДАТА_РОЖДЕНИЯ", "СТАТУС", "ГРУППА", "МАССА_КГ",
    "RFID", "МАТЬ_ИНВНОМЕР", "ОТЕЦ_ИНВНОМЕР",
]
SELEKS_SEX_MAP = {"male": "БЫК", "female": "КОР"}
SELEKS_STATUS_MAP = {
    "active": "АКТИВ", "quarantine": "КАРАНТИН", "sick": "БОЛЕН",
    "culled": "ВЫБР", "deceased": "ПОГИБ", "archived": "АРХИВ",
}


def safe_cell(value) -> str:
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_PREFIXES):
        # отрицательные числа (масса и т.п.) — не формула
        try:
            float(text)
            return text
        except ValueError:
            return "'" + text
    return text


def animal_row(a) -> list[str]:
    return [safe_cell(v) for v in (
        a.inventory_number, a.name, a.species.name, a.breed.name, a.sex,
        a.date_of_birth, a.status, a.current_group.name if a.current_group else "",
        a.last_weight if a.last_weight is not None else "", a.rfid_tag,
    )]


def seleks_row(a) -> list[str]:
    return [safe_cell(v) for v in (
        a.inventory_number, a.name, a.species.name, a.breed.name,
        SELEKS_SEX_MAP.get(a.sex, a.sex), a.date_of_birth.strftime("%d.%m.%Y"),
        SELEKS_STATUS_MAP.get(a.status, a.status),
        a.current_group.name if a.current_group else "",
        a.last_weight if a.last_weight is not None else "", a.rfid_tag,
        a.mother.inventory_number if a.mother else "",
        a.father.inventory_number if a.father else "",
    )]


def _stream_csv(header, rows, *, delimiter=",", encoding="utf-8", bom=False):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter)

    def flush():
        data = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return data.encode(encoding, errors="replace")

    if bom:
        yield "﻿".encode(encoding)
    writer.writerow(header)
    yield flush()
    for row in rows:
        writer.writerow(row)
        if buffer.tell() > 64 * 1024:
            yield flush()
    yield flush()


def csv_response(queryset, filename="animals.csv"):
    rows = (animal_row(a) for a in queryset.iterator(chunk_size=500))
    response = StreamingHttpResponse(
        _stream_csv(ANIMAL_HEADERS, rows, bom=True), content_type="text/csv; charset=utf-8",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def seleks_response(queryset, filename="seleks_export.csv"):
    rows = (seleks_row(a) for a in queryset.iterator(chunk_size=500))
    response = StreamingHttpResponse(
        _stream_csv(SELEKS_HEADERS, rows, delimiter=";", encoding="cp1251"),
        content_type="text/csv; charset=windows-1251",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def xlsx_response(queryset, filename="animals.xlsx"):
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font

    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(gettext("Животные"))
    bold = Font(bold=True)
    header = []
    for name in ANIMAL_HEADERS:
        cell = WriteOnlyCell(ws, value=name)
        cell.font = bold
        header.append(cell)
    ws.append(header)
    for a in queryset.iterator(chunk_size=500):
        ws.append(animal_row(a))
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response
