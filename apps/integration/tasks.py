"""
Celery-задачи Outbox / AMS state machine.

Три задачи:
    outbox_retry         — каждые 5 минут, отправляет PENDING/FAILED события
    outbox_poll_results  — каждую минуту, опрашивает AWAITING_RESULT события
    dead_letter_notify   — каждый час, уведомляет admin о DEAD_LETTER

Race-safety:
    выборка id — короткий запрос; затем каждое событие «арендуется» условным
    UPDATE (next_retry_at / next_poll_at сдвигается на LEASE_SECONDS) —
    несколько воркеров не возьмут одно событие (тест test_concurrency.py).
    HTTP-вызов к ВетИС выполняется после аренды, вне транзакции и без
    блокировок строк; повторная отправка после падения воркера безопасна
    благодаря localTransactionId. Бюджет запуска — RUN_BUDGET_SECONDS.
"""
from __future__ import annotations

from datetime import timedelta

import structlog
from celery import shared_task
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)


def _ready_filter(now):
    """PENDING без next_retry_at OR FAILED с истёкшим backoff."""
    return Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)


def _ready_to_poll(now):
    """AWAITING_RESULT с истёкшим next_poll_at."""
    return Q(next_poll_at__isnull=True) | Q(next_poll_at__lte=now)


def _claim(queryset, lease_field: str) -> bool:
    """
    Атомарно «арендовать» событие: условный UPDATE сдвигает время следующей
    обработки на LEASE_SECONDS вперёд. Возвращает True, если аренду получил
    этот воркер (событие всё ещё в нужном статусе и готово к обработке).

    HTTP-вызов к ВетИС выполняется ПОСЛЕ этого, вне транзакции: нет долгих
    блокировок строк, а параллельный воркер событие не
    возьмёт (двойная отправка исключена). Если воркер упадёт, событие
    вернётся в работу после истечения аренды; повторная отправка безопасна
    благодаря localTransactionId (ВетИС дедуплицирует заявки).
    """
    from .models import OutboxEvent

    lease_until = timezone.now() + timedelta(seconds=OutboxEvent.LEASE_SECONDS)
    return queryset.update(**{lease_field: lease_until}) == 1


# Бюджет одного запуска задачи: следующий запуск (beat) продолжит с места
# остановки; так задача ВетИС не занимает воркер на десятки минут, пока PDF,
# импорт и бэкапы ждут в очереди.
RUN_BUDGET_SECONDS = 120


def _out_of_budget(started) -> bool:
    return (timezone.now() - started).total_seconds() > RUN_BUDGET_SECONDS


# ---------------------------------------------------------------------------
# Submit-фаза
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.outbox_retry", soft_time_limit=280, time_limit=300)
def outbox_retry(batch_size: int = 50):
    """Submit-фаза AMS: отправляет в ВетИС события PENDING и FAILED (по backoff)."""
    from django.conf import settings

    from .models import OutboxEvent
    from .services import process_outbox_event

    if not getattr(settings, "HERRIOT_ENABLED", False):
        pending = OutboxEvent.objects.filter(status=OutboxEvent.EventStatus.PENDING).count()
        if pending:
            logger.info("outbox_disabled_events_queued", pending=pending)
        return 0

    started = now = timezone.now()
    statuses = [OutboxEvent.EventStatus.PENDING, OutboxEvent.EventStatus.FAILED]
    candidate_ids = list(
        OutboxEvent.objects.filter(status__in=statuses).filter(_ready_filter(now))
        .order_by("created_at").values_list("id", flat=True)[:batch_size]
    )

    processed = 0
    for event_id in candidate_ids:
        if _out_of_budget(started):
            logger.info("outbox_retry_budget_exhausted", processed=processed)
            break
        ready = OutboxEvent.objects.filter(pk=event_id, status__in=statuses).filter(_ready_filter(now))
        if not _claim(ready, "next_retry_at"):
            continue  # уже взят другим воркером или статус изменился
        try:
            process_outbox_event(OutboxEvent.objects.get(pk=event_id))
            processed += 1
        except Exception as exc:
            logger.error("outbox_retry_event_failed", event_id=str(event_id), error=str(exc), exc_info=True)

    if processed:
        logger.info("outbox_retry_completed", processed=processed)
    return processed


# ---------------------------------------------------------------------------
# Poll-фаза
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.outbox_poll_results", soft_time_limit=280, time_limit=300)
def outbox_poll_results(batch_size: int = 100):
    """
    Poll-фаза AMS: опрашивает AWAITING_RESULT события.

    Запускается каждую минуту. Каждое событие имеет свой next_poll_at
    с exponential backoff (30с → 30 мин), так что polling не флудит.
    """
    from django.conf import settings

    from .models import OutboxEvent
    from .services import poll_outbox_event

    if not getattr(settings, "HERRIOT_ENABLED", False):
        return 0

    started = now = timezone.now()
    awaiting = OutboxEvent.EventStatus.AWAITING_RESULT
    candidate_ids = list(
        OutboxEvent.objects.filter(status=awaiting).filter(_ready_to_poll(now))
        .order_by("submitted_at").values_list("id", flat=True)[:batch_size]
    )

    polled = 0
    for event_id in candidate_ids:
        if _out_of_budget(started):
            logger.info("outbox_poll_budget_exhausted", polled=polled)
            break
        ready = OutboxEvent.objects.filter(pk=event_id, status=awaiting).filter(_ready_to_poll(now))
        if not _claim(ready, "next_poll_at"):
            continue
        try:
            poll_outbox_event(OutboxEvent.objects.get(pk=event_id))
            polled += 1
        except Exception as exc:
            logger.error("outbox_poll_event_failed", event_id=str(event_id), error=str(exc), exc_info=True)

    if polled:
        logger.info("outbox_poll_completed", polled=polled)
    return polled


# ---------------------------------------------------------------------------
# Dead-letter уведомления
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.reconcile_vetis_changes")
def reconcile_vetis_changes():
    """
    Раз в час: pull изменений из Хорриот для всех активных tenant'ов.

    Тянет изменения по трём сущностям (animal, vet_event, identifier) —
    затем сопоставляет record_uuid и создаёт ReconciliationConflict при
    расхождении локальной и удалённой версии.
    """
    from .reconciliation import pull_changes_for_all_tenants

    totals = {"fetched": 0, "updated": 0, "conflicts": 0, "unknown": 0}
    for entity_type in ("animal", "vet_event", "identifier"):
        summaries = pull_changes_for_all_tenants(entity_type)
        for s in summaries:
            totals["fetched"] += s.fetched
            totals["updated"] += s.updated
            totals["conflicts"] += s.conflicts
            totals["unknown"] += s.unknown
    if totals["fetched"]:
        logger.info("vetis_reconciliation_tick_completed", **totals)
    return totals


@shared_task(name="apps.integration.tasks.refresh_vetis_dictionaries")
def refresh_vetis_dictionaries():
    """
    Раз в сутки: полная синхронизация справочников Цербера в локальный кэш.

    В dev (VETIS_ENV=mock) возвращает фиксированный набор записей из
    MockDictionaryServiceClient. В prod делает SOAP-запросы к DictionaryService.
    """
    from .dictionaries import refresh_all_dictionaries
    from .models import VetisDictionaryEntry

    expected = len(VetisDictionaryEntry.DictName.choices)
    results = refresh_all_dictionaries()
    total_fetched = sum(r.fetched for r in results)
    total_created = sum(r.created for r in results)
    total_updated = sum(r.updated for r in results)
    failed = expected - len(results)
    summary = {"dicts": len(results), "failed": failed, "fetched": total_fetched}
    if not results:
        # раньше задача сообщала «completed», даже если упали все справочники (M5)
        logger.error("vetis_dictionaries_refresh_failed_all", expected=expected, exc_info=False)
        raise RuntimeError(gettext("Не обновлён ни один справочник ВетИС — см. журнал vetis_dict_refresh_failed."))
    log = logger.warning if failed else logger.info
    log("vetis_dictionaries_refresh_completed", created=total_created, updated=total_updated, **summary)
    return summary


@shared_task(name="apps.integration.tasks.dead_letter_notify")
def dead_letter_notify():
    """
    Каждый час: уведомить администраторов хозяйства о НОВЫХ проблемных
    событиях ВетИС (DEAD_LETTER, REJECTED, EXPIRED, MANUAL).

    Признак «уведомлено» хранится в OutboxEvent.notified_at и ставится только
    после успешного создания уведомления: при сбое доставки событие попадёт
    в следующий запуск (раньше метка ставилась до доставки).
    """
    from apps.accounts.models import User
    from apps.notifications.services import create_notification

    from .models import OutboxEvent

    problem_statuses = [
        OutboxEvent.EventStatus.DEAD_LETTER,
        OutboxEvent.EventStatus.REJECTED,
        OutboxEvent.EventStatus.EXPIRED,
        OutboxEvent.EventStatus.MANUAL,
    ]
    fresh = OutboxEvent.objects.filter(status__in=problem_statuses, notified_at__isnull=True)
    if not fresh.exists():
        return 0

    notified = 0
    # order_by() снимает сортировку модели (created_at): иначе DISTINCT идёт по
    # паре (tenant_id, created_at) и администратор получает письмо на каждое событие.
    for tenant_id in fresh.order_by().values_list("tenant_id", flat=True).distinct():
        per_tenant = fresh.filter(tenant_id=tenant_id)
        ids = list(per_tenant.values_list("id", flat=True))
        counts = {status: per_tenant.filter(status=status).count() for status in problem_statuses}

        total = len(ids)

        def message(counts=counts, total=total):
            labels = {
                OutboxEvent.EventStatus.DEAD_LETTER: gettext("не отправлено"),
                OutboxEvent.EventStatus.REJECTED: gettext("отклонено ВетИС"),
                OutboxEvent.EventStatus.EXPIRED: gettext("истёк срок ответа"),
                OutboxEvent.EventStatus.MANUAL: gettext("требует ручной обработки"),
            }
            summary = ", ".join(f"{labels[s]}: {n}" for s, n in counts.items() if n)
            return gettext("Новые проблемные события ({len}): {summary}. Разбор и повторная отправка: "
                           "раздел «Обмен с ВетИС» (/sync/outbox/).").format(len=total, summary=summary)

        admins = list(User.objects.filter(tenant_id=tenant_id, role="admin", is_active=True))
        if not admins:
            logger.warning("dead_letter_notify_no_admins", tenant_id=str(tenant_id), events=len(ids))
            continue
        try:
            for admin_user in admins:
                create_notification(
                    user=admin_user,
                    title=lambda: gettext("Проблемы обмена с ВетИС"),
                    message=message,
                    notification_type="integration_error",
                    tenant=admin_user.tenant,
                )
        except Exception as exc:
            logger.error("dead_letter_notify_failed", tenant_id=str(tenant_id), error=str(exc), exc_info=True)
            continue
        OutboxEvent.objects.filter(pk__in=ids).update(notified_at=timezone.now())
        notified += len(ids)
        logger.warning("vetis_problem_events_notified", tenant_id=str(tenant_id), events=len(ids))
    return notified
