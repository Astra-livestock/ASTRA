"""
API-эндпоинты для аналитики — данные для Chart.js.
"""

from datetime import timedelta

from django.db.models import Avg, Count
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.translation import gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.core.models import Animal, HousingGroup, localize_rows, localized_name
from apps.core.services import headcount_annotation
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord


def _months_param(request, default: int) -> int:
    """?months=N — защищённый разбор: мусор не должен давать HTTP 500."""
    try:
        months = int(request.query_params.get("months", default))
    except (TypeError, ValueError):
        return default
    return max(1, min(months, 120))


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Состав стада по видам и статусам"))
class HerdCompositionView(APIView):
    """Распределение стада по видам и статусам — для Chart.js pie/bar."""

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "report:read"
    write_permission = "report:read"

    def get(self, request):
        tenant = request.user.tenant
        if not tenant:
            return Response({"by_species": [], "by_status": []})

        animals = Animal.objects.filter(tenant=tenant)

        by_species = localize_rows(
            animals.values("species__name", "species__name_en", "species__code")
            .annotate(count=Count("id"))
            .order_by("-count")
        )

        by_status = list(
            animals.values("status")
            .annotate(count=Count("id"))
            .order_by("-count")
        )

        return Response({
            "by_species": by_species,
            "by_status": by_status,
            "total": animals.count(),
        })


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Средний вес по месяцам и видам (?months=12)"))
class WeightAnalyticsView(APIView):
    """Аналитика привесов: средний вес по месяцам, по видам."""

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "report:read"
    write_permission = "report:read"

    def get(self, request):
        tenant = request.user.tenant
        if not tenant:
            return Response({"monthly": [], "monthly_by_species": [], "by_species": []})

        months = _months_param(request, 12)
        since = timezone.localdate() - timedelta(days=months * 30)

        weighings = WeighingRecord.objects.filter(
            tenant=tenant, is_effective=True, event_date__gte=since,
        )

        monthly = list(
            weighings.annotate(month=TruncMonth("event_date"))
            .values("month")
            .annotate(avg_weight=Avg("weight"), count=Count("id"))
            .order_by("month")
        )
        for item in monthly:
            item["month"] = item["month"].isoformat()
            item["avg_weight"] = float(item["avg_weight"])

        # Средний вес по видам отдельно: общий средний овец (~50 кг) и КРС (~500 кг)
        # зависит от того, кого больше взвешивали в месяце, и смысла не имеет.
        monthly_by_species: dict[str, list[dict]] = {}
        for row in (
            weighings.annotate(month=TruncMonth("event_date"))
            .values("animal__species__name", "animal__species__name_en", "month")
            .annotate(avg_weight=Avg("weight"), count=Count("id"))
            .order_by("animal__species__name", "month")
        ):
            species_label = localized_name(row["animal__species__name"], row["animal__species__name_en"])
            monthly_by_species.setdefault(species_label, []).append(
                {"month": row["month"].isoformat(), "avg_weight": float(row["avg_weight"]), "count": row["count"]},
            )

        by_species = localize_rows(
            weighings.values("animal__species__name", "animal__species__name_en")
            .annotate(avg_weight=Avg("weight"), count=Count("id"))
            .order_by("-avg_weight"),
            prefix="animal__species__",
        )
        for item in by_species:
            item["avg_weight"] = float(item["avg_weight"])

        return Response({
            "monthly": monthly,
            "monthly_by_species": [{"species": name, "points": points} for name, points in monthly_by_species.items()],
            "by_species": by_species,
        })


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Число действующих событий за период (?months=6)"))
class EventsAnalyticsView(APIView):
    """Статистика событий: количество по типам и месяцам."""

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "report:read"
    write_permission = "report:read"

    def get(self, request):
        tenant = request.user.tenant
        if not tenant:
            return Response({"summary": {}, "monthly": []})

        months = _months_param(request, 6)
        since = timezone.localdate() - timedelta(days=months * 30)

        summary = {
            "weighings": WeighingRecord.objects.filter(
                tenant=tenant, is_effective=True, event_date__gte=since,
            ).count(),
            "transfers": TransferRecord.objects.filter(
                tenant=tenant, is_effective=True, event_date__gte=since,
            ).count(),
            "cullings": CullingDecision.objects.filter(
                tenant=tenant, is_effective=True, event_date__gte=since,
            ).count(),
        }

        from apps.veterinary.models import VeterinaryAction
        summary["vet_actions"] = VeterinaryAction.objects.filter(
            tenant=tenant, is_effective=True, event_date__gte=since,
        ).count()

        return Response({"summary": summary, "period_months": months})


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Заполненность групп содержания"))
class GroupOccupancyView(APIView):
    """Заполненность групп содержания."""

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "report:read"
    write_permission = "report:read"

    def get(self, request):
        tenant = request.user.tenant
        if not tenant:
            return Response({"groups": []})

        groups = (
            HousingGroup.objects.filter(tenant=tenant)
            .select_related("location", "species")
            .annotate(animal_count=headcount_annotation())
        )
        from apps.cv.models import HeadcountReconciliation

        # Последняя сверка с подтверждённым подсчётом камерой по каждой группе.
        latest = {
            r.target_group_id: r
            for r in HeadcountReconciliation.objects.filter(tenant=tenant)
            .order_by("target_group_id", "-created_at").distinct("target_group_id")
        }

        data = []
        for g in groups:
            recon = latest.get(g.id)
            data.append({
                "id": str(g.id),
                "name": g.name,
                "location": g.location.name,
                "species": g.species.label,
                "capacity": g.capacity,
                "animal_count": g.animal_count,
                "occupancy_pct": round(g.animal_count / g.capacity * 100, 1) if g.capacity else None,
                "camera_check": {
                    "reconciliation": str(recon.id),
                    "observed_count": recon.observed_count,
                    "expected_count": recon.expected_count,
                    "discrepancy": recon.discrepancy,
                    "status": recon.status,
                    "checked_at": recon.snapshot_at.isoformat(),
                } if recon else None,
            })

        return Response({"groups": data})
