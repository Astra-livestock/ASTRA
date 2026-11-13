"""
Сервисы apps.cis: построение выгрузок, сериализация ExportPayload в файл,
формирование GovExportJob.

Файл записывается в MEDIA_ROOT/cis_exports/<tenant>/<job_id>.csv|json|xml.
Скачивание выполняется через web-view, который проверяет принадлежность tenant.
"""
from __future__ import annotations

import csv
import io
import json
import os
from datetime import date

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

from apps.cis.adapters import get_adapter
from apps.cis.adapters.base import ExportPayload
from apps.cis.models import CountryProfile, GovExportJob


def get_or_create_country_profile(country_code: str) -> CountryProfile:
    """
    Получить профиль страны, при отсутствии создать минимально-валидный.
    Используется при импорте tenant'ов из старых конфигов, где CountryProfile
    мог не быть загружен.
    """
    code = (country_code or "RU").upper()
    profile, created = CountryProfile.objects.get_or_create(
        code=code,
        defaults={
            "name_ru": code,
            "currency_code": _DEFAULT_CURRENCY.get(code, "USD"),
            "currency_symbol": _DEFAULT_SYMBOL.get(code, ""),
            "locale": _DEFAULT_LOCALE.get(code, "ru-RU"),
            "weight_unit": "kg",
            "distance_unit": "km",
            "gov_system": _DEFAULT_GOV_SYSTEM.get(code, CountryProfile.GovSystem.VETIS),
            "timezone": _DEFAULT_TZ.get(code, "Europe/Moscow"),
            "identifier_length": _DEFAULT_IDENT_LEN.get(code, 0),
        },
    )
    return profile


_DEFAULT_CURRENCY = {"RU": "RUB", "KZ": "KZT", "BY": "BYN", "UZ": "UZS", "KG": "KGS"}
_DEFAULT_SYMBOL = {"RU": "₽", "KZ": "₸", "BY": "Br", "UZ": "сум", "KG": "сом"}
_DEFAULT_LOCALE = {"RU": "ru-RU", "KZ": "ru-KZ", "BY": "ru-BY", "UZ": "ru-UZ", "KG": "ru-KG"}
_DEFAULT_GOV_SYSTEM = {
    "RU": CountryProfile.GovSystem.VETIS,
    "KZ": CountryProfile.GovSystem.ISJ_KZ,
    "BY": CountryProfile.GovSystem.AIS_BY,
    "UZ": CountryProfile.GovSystem.UZAGRO,
    "KG": CountryProfile.GovSystem.AGROKG,
}
_DEFAULT_TZ = {
    "RU": "Asia/Yekaterinburg",
    "KZ": "Asia/Almaty",
    "BY": "Europe/Minsk",
    "UZ": "Asia/Tashkent",
    "KG": "Asia/Bishkek",
}
_DEFAULT_IDENT_LEN = {"RU": 14, "KZ": 11, "BY": 11, "UZ": 0, "KG": 0}


def serialize_payload(payload: ExportPayload, *, file_format: str) -> tuple[bytes, str]:
    """
    Сериализовать ExportPayload в bytes + расширение файла.
    Поддерживается csv | json | xml (XML — простой плоский элемент-обёртка).
    """
    if file_format == GovExportJob.Format.CSV:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow(payload.headers)
        for row in payload.rows:
            writer.writerow(row)
        return buf.getvalue().encode("utf-8-sig"), "csv"

    if file_format == GovExportJob.Format.JSON:
        data = {
            "metadata": payload.metadata,
            "headers": payload.headers,
            "rows": payload.rows,
        }
        return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"), "json"

    if file_format == GovExportJob.Format.XML:
        # Лёгкий XML-формат: <export><meta/><records><record><field name=…>…
        # Без external XML lib — проект уже использует defusedxml только для
        # парсинга SOAP. Тут — простая сериализация с экранированием.
        from xml.sax.saxutils import escape

        parts: list[str] = ['<?xml version="1.0" encoding="utf-8"?>', "<export>"]
        parts.append("  <meta>")
        for k, v in payload.metadata.items():
            parts.append(f"    <{k}>{escape(str(v))}</{k}>")
        parts.append("  </meta>")
        parts.append("  <records>")
        for row in payload.rows:
            parts.append("    <record>")
            for h, val in zip(payload.headers, row, strict=False):
                parts.append(f"      <{h}>{escape(str(val))}</{h}>")
            parts.append("    </record>")
        parts.append("  </records>")
        parts.append("</export>")
        return ("\n".join(parts)).encode("utf-8"), "xml"

    raise ValueError(gettext('Неподдерживаемый формат: {file_format}').format(file_format=file_format))


def write_export_file(*, job: GovExportJob, payload: ExportPayload) -> str:
    """
    Записать payload в файл MEDIA_ROOT/cis_exports/<tenant>/<job_id>.<ext>.
    Возвращает относительный путь (для UI и FileResponse).
    """
    body, ext = serialize_payload(payload, file_format=job.file_format)
    rel_dir = os.path.join("cis_exports", str(job.tenant_id))
    abs_dir = os.path.join(settings.MEDIA_ROOT, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)
    rel_path = os.path.join(rel_dir, f"{job.id}.{ext}")
    abs_path = os.path.join(settings.MEDIA_ROOT, rel_path)
    with open(abs_path, "wb") as fh:
        fh.write(body)
    return rel_path


def run_export_job(job: GovExportJob) -> GovExportJob:
    """
    Выполнить exportJob: подобрать адаптер, собрать payload, записать файл,
    обновить статус. Идемпотентен по статусу READY (если уже READY — no-op).
    """
    if job.status in (GovExportJob.Status.READY, GovExportJob.Status.SUBMITTED,
                      GovExportJob.Status.ACCEPTED):
        return job

    job.status = GovExportJob.Status.IN_PROGRESS
    job.save(update_fields=["status", "updated_at"])

    try:
        adapter = get_adapter(job.country_code)
        if job.job_type == GovExportJob.JobType.ANIMAL_REGISTRY:
            payload = adapter.build_animal_registry(
                tenant=job.tenant,
                period_from=job.period_from,
                period_to=job.period_to,
            )
        elif job.job_type == GovExportJob.JobType.VET_EVENTS:
            payload = adapter.build_vet_events(
                tenant=job.tenant,
                period_from=job.period_from or date(2000, 1, 1),
                period_to=job.period_to or timezone.localdate(),
            )
        else:
            # FULL/IDENTIFIERS/TRANSFERS/CULLINGS адаптерами не реализованы:
            # раньше вместо них молча выгружался реестр животных.
            raise NotImplementedError(
                gettext("Тип выгрузки «{job_type}» пока не поддерживается: доступны реестр животных и "
                        "ветеринарные события.").format(job_type=job.get_job_type_display()),
            )

        rel_path = write_export_file(job=job, payload=payload)
        job.mark_ready(file_path=rel_path, record_count=len(payload.rows))
    except Exception as exc:  # noqa: BLE001 — фиксируем любую ошибку и не падаем
        job.mark_error(f"{type(exc).__name__}: {exc}")
    return job
