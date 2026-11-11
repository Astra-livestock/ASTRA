"""
Web-views для IoT-домена (Phase 3 §B/§C).

Страницы:
    /iot/devices/        — список устройств фермы (фильтры по типу/статусу)
    /iot/devices/<pk>/   — карточка устройства + последняя телеметрия

Tenant isolation: get_object_or_404(... tenant=request.user.tenant).
Доступ: право iot:read.
"""
from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from apps.accounts.decorators import permission_required

from .models import IoTDevice, TelemetryRecord


@permission_required("iot:read")
def device_list(request):
    """Список IoT-устройств фермы с фильтрами."""
    tenant = request.user.tenant
    qs = (
        IoTDevice.objects.filter(tenant=tenant)
        .select_related("location", "housing_group")
        if tenant else IoTDevice.objects.none()
    )

    device_type = request.GET.get("type")
    if device_type:
        qs = qs.filter(device_type=device_type)
    status_filter = request.GET.get("status")
    if status_filter:
        qs = qs.filter(status=status_filter)
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(external_id__icontains=q))

    qs = qs.order_by("-created_at")

    paginator = Paginator(qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    # Подсчёт «молчащих» устройств — не отвечают > 1 часа.
    silence_threshold = timezone.now() - timedelta(hours=1)
    silent_count = qs.filter(
        last_seen_at__lt=silence_threshold, status="active",
    ).count() if tenant else 0

    return render(request, "iot/device_list.html", {
        "devices": page_obj,
        "page_obj": page_obj,
        "device_types": IoTDevice.DeviceType.choices,
        "statuses": IoTDevice.Status.choices,
        "silent_count": silent_count,
        "q": q,
    })


@permission_required("iot:read")
def device_detail(request, pk):
    """
    Карточка устройства.

    На странице:
        - метаданные устройства (тип, статус, локация, прошивка, last_seen_at)
        - последние 50 telemetry records
    """
    tenant = request.user.tenant
    device = get_object_or_404(
        IoTDevice.objects.select_related("location", "housing_group"),
        pk=pk, tenant=tenant,
    )
    telemetry = (
        TelemetryRecord.objects
        .filter(device=device)
        .order_by("-measured_at")[:50]
    )

    # Свежесть устройства: если last_seen_at старше 5 минут → "warning",
    # старше 1 часа → "danger".
    now = timezone.now()
    freshness = "ok"
    if device.last_seen_at is None:
        freshness = "unknown"
    elif now - device.last_seen_at > timedelta(hours=1):
        freshness = "danger"
    elif now - device.last_seen_at > timedelta(minutes=5):
        freshness = "warning"

    return render(request, "iot/device_detail.html", {
        "device": device,
        "telemetry": telemetry,
        "freshness": freshness,
    })
