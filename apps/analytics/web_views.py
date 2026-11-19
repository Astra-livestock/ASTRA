"""Web views для аналитики — Chart.js дашборд + PDF-экспорт.

PDF-генерация переведена на async-flow через Celery:
1. POST/GET → создаём task → возвращаем страницу с polling'ом по task_key
2. AJAX /pdf-status/{task_key}/ → JSON {status, url, error}
3. Когда status=ready → клиент перенаправляется на url
"""

import uuid
from datetime import timedelta

import structlog
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import get_language, gettext

from apps.accounts.decorators import permission_required

from .tasks import (
    _set_status,
    generate_animal_card_pdf_task,
    generate_herd_report_pdf_task,
    get_status,
)

logger = structlog.get_logger(__name__)


@permission_required("report:read")
def analytics_dashboard(request):
    """Страница аналитики с Chart.js графиками."""
    return render(request, "analytics/dashboard.html")


@permission_required("report:read")
def farm_health_dashboard(request):
    """
    Операционный дашборд здоровья стада.
    8 метрик, которые отвечают на вопрос "что прямо сейчас не так":
        1. Животных без взвешивания > 90 дней
        2. Животных без идентификатора (any active)
        3. Животных без RFID (legacy + identifier)
        4. Просроченные ветеринарные процедуры
        5. ADG (avg daily gain) по группам — последние 90 дней
        6. Покрытие вакцинацией — последние 365 дней
        7. Здоровье outbox — pending / failed / dead_letter
        8. Карантин/больные сейчас
    """
    from apps.core.models import Animal, AnimalIdentifier, HousingGroup, localize_rows
    from apps.events.models import WeighingRecord
    from apps.integration.models import OutboxEvent
    from apps.veterinary.models import VeterinaryAction, VetSchedule

    tenant = request.user.tenant
    today = timezone.localdate()
    threshold_90 = today - timedelta(days=90)
    threshold_365 = today - timedelta(days=365)

    if not tenant:
        return render(request, "analytics/farm_health.html", {"tenant": None})

    animals = Animal.objects.filter(tenant=tenant, status__in=Animal.PRESENT_STATUSES)
    total_active = animals.count()

    # 1. Без взвешивания > 90 дней.
    animals_with_recent_weighing = WeighingRecord.objects.filter(
        tenant=tenant, is_effective=True, event_date__gte=threshold_90,
    ).values_list("animal_id", flat=True).distinct()
    no_weighing = animals.exclude(id__in=animals_with_recent_weighing)
    no_weighing_count = no_weighing.count()
    no_weighing_sample = localize_rows(no_weighing.values(
        "id", "inventory_number", "name", "species__name", "species__name_en",
    )[:10])

    # 2. Без любого активного идентификатора.
    animals_with_identifier = AnimalIdentifier.objects.filter(
        tenant=tenant, is_active=True,
    ).values_list("animal_id", flat=True).distinct()
    no_identifier = animals.exclude(id__in=animals_with_identifier)
    no_identifier_count = no_identifier.count()
    no_identifier_sample = localize_rows(no_identifier.values(
        "id", "inventory_number", "name", "species__name", "species__name_en",
    )[:10])

    # 3. Без RFID (ни legacy rfid_tag, ни identifier с типом rfid).
    rfid_identifier_animals = AnimalIdentifier.objects.filter(
        tenant=tenant, is_active=True, identifier_type="rfid",
    ).values_list("animal_id", flat=True).distinct()
    no_rfid = animals.filter(rfid_tag="").exclude(id__in=rfid_identifier_animals)
    no_rfid_count = no_rfid.count()

    # 4. Просроченные процедуры.
    overdue_schedules = VetSchedule.objects.filter(
        tenant=tenant, status__in=[VetSchedule.Status.PLANNED, VetSchedule.Status.OVERDUE],
        scheduled_date__lt=today,
    ).select_related("animal__species", "housing_group", "drug").order_by("scheduled_date")
    overdue_count = overdue_schedules.count()
    overdue_sample = list(overdue_schedules[:10])

    # 5. ADG по группам за последние 90 дней.
    # ADG = (последний вес − первый вес) / интервал в днях, на животное.
    # Группируем по current_group; берём среднее по животным группы.
    # Один запрос на все взвешивания хозяйства (раньше — запрос на каждую
    # группу и загрузка моделей целиком); только нужные поля.
    groups = {g.id: g for g in HousingGroup.objects.filter(tenant=tenant).select_related("species")}
    series_by_animal = {}
    animal_group = {}
    rows = (
        WeighingRecord.objects.filter(
            tenant=tenant, is_effective=True, event_date__gte=threshold_90,
            animal__in=animals, animal__current_group__isnull=False,
        )
        .order_by("animal_id", "event_date")
        .values_list("animal_id", "animal__current_group_id", "event_date", "weight")
    )
    for animal_id, group_id, event_date, weight in rows.iterator(chunk_size=2000):
        series_by_animal.setdefault(animal_id, []).append((event_date, float(weight)))
        animal_group[animal_id] = group_id
    adg_per_group = {}
    for animal_id, series in series_by_animal.items():
        if len(series) < 2:
            continue
        (first_d, first_w), (last_d, last_w) = series[0], series[-1]
        days = (last_d - first_d).days
        if days > 0:
            adg_per_group.setdefault(animal_group[animal_id], []).append((last_w - first_w) / days)
    adg_by_group = [
        {
            "group": groups[gid].name,
            "species": groups[gid].species.label,
            "animals_with_adg": len(values),
            "adg_kg_per_day": round(sum(values) / len(values), 3),
        }
        for gid, values in adg_per_group.items() if gid in groups
    ]
    adg_by_group.sort(key=lambda x: x["adg_kg_per_day"], reverse=True)

    # 6. Покрытие вакцинацией за 365 дней.
    vaccinated_animals = VeterinaryAction.objects.filter(
        tenant=tenant, action_type=VeterinaryAction.ActionType.VACCINATION,
        is_effective=True, event_date__gte=threshold_365,
    ).values_list("animal_id", flat=True).distinct()
    vaccination_coverage_count = animals.filter(id__in=vaccinated_animals).count()
    vaccination_coverage_pct = (
        round(vaccination_coverage_count / total_active * 100, 1)
        if total_active else 0.0
    )

    # 7. Outbox health.
    outbox_pending = OutboxEvent.objects.filter(tenant=tenant, status="pending").count()
    outbox_failed = OutboxEvent.objects.filter(tenant=tenant, status="failed").count()
    outbox_dead = OutboxEvent.objects.filter(tenant=tenant, status="dead_letter").count()
    outbox_oldest_failed = OutboxEvent.objects.filter(
        tenant=tenant, status__in=["failed", "dead_letter"],
    ).order_by("created_at").first()

    # 8. Карантин / больные.
    quarantine_count = Animal.objects.filter(
        tenant=tenant, status__in=[Animal.Status.QUARANTINE, Animal.Status.SICK],
    ).count()
    quarantine_animals = Animal.objects.filter(
        tenant=tenant, status__in=[Animal.Status.QUARANTINE, Animal.Status.SICK],
    ).select_related("species", "current_group")[:10]

    context = {
        "tenant": tenant,
        "total_active": total_active,
        "metrics": {
            "no_weighing": {
                "count": no_weighing_count,
                "pct": round(no_weighing_count / total_active * 100, 1) if total_active else 0,
                "sample": no_weighing_sample,
            },
            "no_identifier": {
                "count": no_identifier_count,
                "pct": round(no_identifier_count / total_active * 100, 1) if total_active else 0,
                "sample": no_identifier_sample,
            },
            "no_rfid": {
                "count": no_rfid_count,
                "pct": round(no_rfid_count / total_active * 100, 1) if total_active else 0,
            },
            "overdue_schedules": {
                "count": overdue_count,
                "sample": overdue_sample,
            },
            "count_discrepancies": _open_count_discrepancies(tenant),
            "adg_by_group": adg_by_group,
            "vaccination_coverage": {
                "covered": vaccination_coverage_count,
                "total": total_active,
                "pct": vaccination_coverage_pct,
            },
            "outbox": {
                "pending": outbox_pending,
                "failed": outbox_failed,
                "dead_letter": outbox_dead,
                "oldest_failed": outbox_oldest_failed,
            },
            "quarantine": {
                "count": quarantine_count,
                "animals": quarantine_animals,
            },
        },
    }
    return render(request, "analytics/farm_health.html", context)


@permission_required("report:export")
def pdf_animal_card(request, pk):
    """
    PDF-карточка животного — async через Celery.
    GET → создаёт задачу, отдаёт страницу ожидания.
    """
    tenant_id = str(request.user.tenant_id) if request.user.tenant_id else None
    if not tenant_id:
        return render(request, "analytics/pdf_pending.html", {
            "error": gettext("Пользователь не привязан к хозяйству."),
        })

    # Обновление страницы не ставит новую задачу, пока прежняя актуальна
    reuse_key = f"pdf_active:{request.user.pk}:{get_language()}:animal:{pk}"
    task_key = cache.get(reuse_key)
    status = get_status(task_key) if task_key else None
    if status and status.get("status") in ("queued", "processing", "ready"):
        return render(request, "analytics/pdf_pending.html", {
            "task_key": task_key, "title": gettext("PDF-карточка животного"),
            "back_url": request.META.get("HTTP_REFERER", "/animals/"),
        })
    task_key = f"animal_pdf_{uuid.uuid4().hex}"
    cache.set(reuse_key, task_key, 300)
    _set_status(task_key, {"status": "queued", "message": gettext("В очереди...")}, tenant_id)
    try:
        generate_animal_card_pdf_task.delay(
            animal_id=str(pk),
            tenant_id=tenant_id,
            task_key=task_key,
        )
    except Exception as exc:  # брокер недоступен (M8)
        logger.error("pdf_enqueue_failed", task_key=task_key, error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error",
                               "error": gettext("Фоновая обработка временно недоступна. Повторите позже.")}, tenant_id)

    return render(request, "analytics/pdf_pending.html", {
        "task_key": task_key,
        "title": gettext("PDF-карточка животного"),
        "back_url": request.META.get("HTTP_REFERER", "/animals/"),
    })


@permission_required("report:export")
def pdf_herd_report(request):
    """PDF-отчёт по стаду — async."""
    tenant_id = str(request.user.tenant_id) if request.user.tenant_id else None
    if not tenant_id:
        return render(request, "analytics/pdf_pending.html", {
            "error": gettext("Пользователь не привязан к хозяйству."),
        })

    species_code = request.GET.get("species") or None

    task_key = f"herd_pdf_{uuid.uuid4().hex}"
    _set_status(task_key, {"status": "queued", "message": gettext("В очереди...")}, tenant_id)
    try:
        generate_herd_report_pdf_task.delay(
            tenant_id=tenant_id,
            species_code=species_code,
            task_key=task_key,
        )
    except Exception as exc:  # брокер недоступен (M8)
        logger.error("pdf_enqueue_failed", task_key=task_key, error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error",
                               "error": gettext("Фоновая обработка временно недоступна. Повторите позже.")}, tenant_id)

    return render(request, "analytics/pdf_pending.html", {
        "task_key": task_key,
        "title": gettext("PDF-отчёт по стаду"),
        "back_url": request.META.get("HTTP_REFERER", "/analytics/"),
    })


@permission_required("report:export")
def pdf_status(request, task_key):
    """AJAX-endpoint для опроса статуса PDF-задачи."""
    from apps.core import async_status

    # Статус и ссылка на PDF видны только своему хозяйству
    data = async_status.get_status_for(task_key, request.user)
    if data is None:
        return JsonResponse({"status": "unknown", "message": gettext("Задача не найдена или истекла.")})
    return JsonResponse(data)


def _open_count_discrepancies(tenant) -> dict:
    """Открытые расхождения подтверждённого подсчёта камерой с учётом групп."""
    from apps.cv.models import HeadcountReconciliation

    qs = HeadcountReconciliation.objects.filter(
        tenant=tenant, status=HeadcountReconciliation.Status.OPEN,
    ).select_related("target_group").order_by("-created_at")
    return {"count": qs.count(), "sample": list(qs[:10])}
