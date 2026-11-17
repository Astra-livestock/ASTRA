"""Главная страница (дашборд)."""

import structlog
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.events.models import TransferRecord, WeighingRecord

from ..models import Animal, HousingGroup, localize_rows

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@login_required
def dashboard(request):
    """Главная страница. Роли без доступа к поголовью (support) — на свой раздел."""
    from apps.accounts.permissions import user_has_permission

    if not user_has_permission(request.user, "animal:read"):
        if user_has_permission(request.user, "sync:read"):
            return redirect("outbox_list")
        return HttpResponseForbidden(gettext("Недостаточно прав для данной операции."))
    tenant = request.user.tenant
    if not tenant:
        return render(request, "dashboard.html", {"stats": {}, "tenant": None})

    animals = Animal.objects.filter(tenant=tenant)
    today = timezone.localdate()
    role = request.user.role

    # Агрегаты дашборда кэшируются на минуту на хозяйство: главная страница
    # открывается чаще всего, а счётчики не обязаны быть точными до секунды
    from django.core.cache import cache

    cache_key = f"dashboard:{tenant.pk}:{today.isoformat()}"
    cached = cache.get(cache_key)
    if cached is None:
        cached = {
            "stats": {
                "total_animals": animals.count(),
                "active_animals": animals.filter(status=Animal.Status.ACTIVE).count(),
                "groups_count": HousingGroup.objects.filter(tenant=tenant).count(),
                "events_today": WeighingRecord.objects.filter(
                    tenant=tenant, event_date=today, is_effective=True,
                ).count() + TransferRecord.objects.filter(
                    tenant=tenant, event_date=today, is_effective=True,
                ).count(),
            },
            "species_stats": list(
                animals.filter(status=Animal.Status.ACTIVE)
                .values("species__name", "species__name_en")
                .annotate(count=Count("id"))
                .order_by("-count"),
            ),
        }
        cache.set(cache_key, cached, 60)
    stats, species_stats = cached["stats"], localize_rows(cached["species_stats"])

    context = {
        "tenant": tenant,
        "stats": stats,
        "species_stats": species_stats,
        "recent_events": [],
        "user_role": role,
    }

    # --- Vet-specific data ---
    if role in ("vet", "admin"):
        from apps.veterinary.models import VeterinaryAction, VetSchedule

        context["upcoming_schedules"] = (
            VetSchedule.objects.filter(tenant=tenant, status__in=[VetSchedule.Status.PLANNED, VetSchedule.Status.OVERDUE])
            .select_related("animal__species", "housing_group", "drug")
            .order_by("scheduled_date")[:10]
        )
        context["quarantine_animals"] = animals.filter(
            status__in=[Animal.Status.QUARANTINE, Animal.Status.SICK]
        ).select_related("species", "current_group")[:10]
        context["recent_vet_actions"] = (
            VeterinaryAction.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "drug", "recorded_by")
            .order_by("-event_date")[:5]
        )

    # --- Zootech-specific data ---
    if role in ("zootech", "admin"):
        context["recent_weighings"] = (
            WeighingRecord.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "recorded_by")
            .order_by("-event_date")[:10]
        )
        context["recent_transfers"] = (
            TransferRecord.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "from_group", "to_group")
            .order_by("-event_date")[:5]
        )

    # --- Корма на исходе (модуль кормов) ---
    if user_has_permission(request.user, "feed:read"):
        context["feed_critical_items"] = _feed_running_out(tenant)

    # --- Notifications for all ---
    from apps.notifications.models import Notification

    context["unread_notifications"] = (
        Notification.objects.filter(user=request.user, is_read=False, tenant=tenant)
        .order_by("-created_at")[:5]
    )

    return render(request, "dashboard.html", context)


def _feed_running_out(tenant, horizon_days: int = 14, limit: int = 6) -> list[dict]:
    """Корма, которых при текущем расходе хватит меньше чем на horizon_days."""
    from apps.feed.services import feed_horizon_summary

    rows = [
        {"name": r["name"], "unit": r["unit"], "stock": r["stock"], "days": r["days_remaining"],
         "is_critical": r["days_remaining"] < 7}
        for r in feed_horizon_summary(tenant=tenant)
        if r["days_remaining"] is not None and r["days_remaining"] < horizon_days and r["stock"] > 0
    ]
    return sorted(rows, key=lambda r: r["days"])[:limit]
