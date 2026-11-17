"""
Импорт поголовья из Excel (.xlsx) и СЕЛЭКС (.csv) — общий конвейер.

Раньше было две независимые реализации:
СЕЛЭКС выполнялся синхронно в веб-запросе без savepoint на строку (дубликат
RFID → 500 после частичного импорта), читал UTF-8-файл как cp1251
(кракозябры), Excel создавал породу «None» и мог навсегда зависнуть в статусе
«processing». Теперь:

  * разбор формата — parse_excel / parse_seleks → список RawAnimal;
  * проверка и создание — import_rows: одинаковые правила для обоих форматов,
    savepoint на строку (ошибка строки не ломает остальные);
  * выполнение — Celery-задача apps.core.tasks.import_animals_task.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime

from django.db import IntegrityError, transaction
from django.utils import formats, timezone
from django.utils.translation import gettext

SELEKS_SEX_REVERSE = {"БЫК": "male", "КОР": "female", "ТЁЛКА": "female", "ТЕЛКА": "female", "БЫЧОК": "male"}
MAX_ROWS = 50_000
MAX_UNPACKED_BYTES = 200 * 1024 * 1024


class ImportFormatError(ValueError):
    """Файл нельзя разобрать целиком (не тот формат, пустой и т.п.)."""


@dataclass
class RawAnimal:
    row: int
    inventory_number: str
    name: str
    species: str
    breed: str
    sex: str
    date_of_birth: object
    rfid_tag: str = ""


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # 1001.0 из Excel → «1001»
    return str(value).strip()


def decode_text(raw: bytes) -> str:
    """UTF-8 (в т.ч. с BOM) строго, иначе Windows-1251 — формат СЕЛЭКС."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def parse_excel(raw: bytes) -> list[RawAnimal]:
    import zipfile

    import openpyxl

    # .xlsx — zip-архив: проверяем распакованный размер до разбора, иначе
    # небольшой файл-«бомба» исчерпал бы память воркера
    try:
        unpacked = sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(raw)).infolist())
    except zipfile.BadZipFile as exc:
        raise ImportFormatError(gettext("Файл не является Excel-документом (.xlsx).")) from exc
    if unpacked > MAX_UNPACKED_BYTES:
        raise ImportFormatError(gettext("Файл Excel слишком большой после распаковки."))
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        raise ImportFormatError(
            gettext("Не удалось открыть файл. Сохраните его в Excel как «Книга Excel (.xlsx)» и загрузите снова."),
        ) from exc
    try:
        rows = []
        for i, values in enumerate(wb.active.iter_rows(min_row=2, values_only=True), start=2):
            if i - 1 > MAX_ROWS:
                raise ImportFormatError(gettext('Слишком много строк (максимум {MAX_ROWS}).').format(MAX_ROWS=MAX_ROWS))
            values = list(values or ())
            if not any(v not in (None, "") for v in values):
                continue  # пустая строка
            values += [None] * (7 - len(values))
            rows.append(RawAnimal(
                row=i, inventory_number=_text(values[0]), name=_text(values[1]),
                species=_text(values[2]), breed=_text(values[3]), sex=_text(values[4]).lower(),
                date_of_birth=values[5], rfid_tag=_text(values[6]),
            ))
        return rows
    finally:
        wb.close()


def parse_seleks(raw: bytes) -> list[RawAnimal]:
    text = decode_text(raw)
    reader = csv.reader(io.StringIO(text), delimiter=";")
    try:
        next(reader)  # заголовок
    except StopIteration:
        return []
    rows = []
    for i, cols in enumerate(reader, start=2):
        if i - 1 > MAX_ROWS:
            raise ImportFormatError(gettext('Слишком много строк (максимум {MAX_ROWS}).').format(MAX_ROWS=MAX_ROWS))
        if not any(c.strip() for c in cols):
            continue
        cols = [c.strip() for c in cols] + [""] * (10 - len(cols))
        sex_raw = cols[4]
        sex = SELEKS_SEX_REVERSE.get(sex_raw.upper(), sex_raw.lower())
        rows.append(RawAnimal(
            row=i, inventory_number=cols[0], name=cols[1], species=cols[2], breed=cols[3],
            sex=sex, date_of_birth=cols[5], rfid_tag=cols[9],
        ))
    return rows


def _parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(_text(value), fmt).date()  # noqa: DTZ007 — только дата, без времени
        except ValueError:
            continue
    return None


def _get_or_create_breed(species, name: str):
    """
    Порода по имени без учёта регистра. Параллельный импорт может создать ту же
    породу одновременно: UNIQUE(species, name) даст IntegrityError — тогда
    берём созданную другим процессом (раньше падал весь импорт).
    """
    from .models import Breed
    from .reference_names import BREEDS_EN

    breed = (Breed.objects.filter(species=species, name__iexact=name).first()
             or Breed.objects.filter(species=species, name_en__iexact=name).first())
    if breed:
        return breed
    try:
        with transaction.atomic():
            return Breed.objects.create(species=species, name=name, name_en=BREEDS_EN.get(name, ""))
    except IntegrityError:
        return Breed.objects.get(species=species, name__iexact=name)


def import_rows(rows: list[RawAnimal], tenant, *, progress=None) -> tuple[int, list[dict]]:
    """Проверить и создать животных. Возвращает (создано, ошибки по строкам)."""
    from .models import Animal, Breed, Species

    species_by_key = {}
    for sp in Species.objects.all():
        species_by_key[sp.code.lower()] = sp
        species_by_key[sp.name.lower()] = sp
        if sp.name_en:
            species_by_key[sp.name_en.lower()] = sp
    breed_cache: dict[tuple, Breed] = {}
    existing_inv = set(Animal.objects.filter(tenant=tenant).values_list("inventory_number", flat=True))
    existing_rfid = set(
        Animal.objects.filter(tenant=tenant).exclude(rfid_tag="").values_list("rfid_tag", flat=True),
    )

    from apps.licensing.services import allowed_species_codes

    allowed_codes = allowed_species_codes(tenant)
    created, errors = 0, []

    def fail(r, msg):
        errors.append({"row": r.row, "error": msg})

    for n, r in enumerate(rows, start=1):
        if progress and n % 100 == 0:
            progress(n, len(rows))
        if not (r.inventory_number and r.species and r.sex and r.date_of_birth):
            fail(r, gettext("Пустые обязательные поля (номер, вид, пол, дата рождения)"))
            continue
        species = species_by_key.get(r.species.lower())
        if species is None:
            fail(r, gettext('Вид «{species}» не найден').format(species=r.species))
            continue
        if allowed_codes is not None and species.code not in allowed_codes:
            fail(r, gettext('Модуль вида «{name}» не подключён для хозяйства').format(name=species.label))
            continue
        if r.sex not in ("male", "female"):
            fail(r, gettext('Пол «{sex}» не распознан (male/female, БЫК/КОР)').format(sex=r.sex))
            continue
        if not r.breed or r.breed.lower() in ("none", "null"):
            fail(r, gettext("Порода не указана"))
            continue
        dob = _parse_date(r.date_of_birth)
        if dob is None:
            fail(r, gettext('Дата «{date_of_birth}» — ожидается ГГГГ-ММ-ДД или ДД.ММ.ГГГГ').format(date_of_birth=r.date_of_birth))
            continue
        if dob > timezone.localdate():
            fail(r, gettext("Дата рождения {dob} в будущем").format(dob=formats.date_format(dob, "SHORT_DATE_FORMAT")))
            continue
        if r.inventory_number in existing_inv:
            fail(r, gettext('Номер «{inventory_number}» уже есть в хозяйстве').format(inventory_number=r.inventory_number))
            continue
        if r.rfid_tag and r.rfid_tag in existing_rfid:
            fail(r, gettext('RFID «{rfid_tag}» уже есть в хозяйстве').format(rfid_tag=r.rfid_tag))
            continue

        key = (species.id, r.breed.lower())
        if key not in breed_cache:
            breed_cache[key] = _get_or_create_breed(species, r.breed)
        try:
            with transaction.atomic():  # savepoint на строку
                Animal.objects.create(
                    inventory_number=r.inventory_number, name=r.name, species=species,
                    breed=breed_cache[key], sex=r.sex, date_of_birth=dob,
                    rfid_tag=r.rfid_tag, tenant=tenant,
                )
        except IntegrityError:
            fail(r, gettext("Дубликат инвентарного номера или RFID"))
            continue
        except Exception as exc:  # noqa: BLE001 — ошибка конкретной строки, не всего импорта
            import structlog

            structlog.get_logger(__name__).warning("import_row_failed", row=r.row, error=str(exc), exc_info=True)
            fail(r, gettext("Некорректные данные в строке (слишком длинное значение или недопустимый символ)"))
            continue
        existing_inv.add(r.inventory_number)
        if r.rfid_tag:
            existing_rfid.add(r.rfid_tag)
        created += 1
    return created, errors
