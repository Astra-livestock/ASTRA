"""Web views для интеграции — страница конфликтов синхронизации."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apps.accounts.decorators import role_required

from .models import SyncConflictLog


@role_required("admin", "support")
def conflict_list(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "integration/conflict_list.html", {"conflicts": []})

    conflicts = SyncConflictLog.objects.filter(tenant=tenant).select_related("resolved_by")

    # Filter by status
    status = request.GET.get("status", "pending")
    if status == "pending":
        conflicts = conflicts.filter(resolved_at__isnull=True)
    elif status == "resolved":
        conflicts = conflicts.filter(resolved_at__isnull=False)

    return render(request, "integration/conflict_list.html", {
        "conflicts": conflicts[:50],
        "current_status": status,
    })


@role_required("admin", "support")
def conflict_resolve(request, pk):
    tenant = request.user.tenant
    conflict = get_object_or_404(SyncConflictLog, pk=pk, tenant=tenant)

    if request.method == "POST" and not conflict.resolved_at:
        resolution = request.POST.get("resolution")
        if resolution in ("local", "remote", "manual"):
            conflict.resolution = resolution
            conflict.resolved_by = request.user
            conflict.resolved_at = timezone.now()
            conflict.save(update_fields=["resolution", "resolved_by", "resolved_at"])
            labels = {"local": "локальная версия", "remote": "удалённая версия", "manual": "ручное решение"}
            messages.success(request, f"Конфликт разрешён: {labels[resolution]}")

    return redirect("conflict_list")
