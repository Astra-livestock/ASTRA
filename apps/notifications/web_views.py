"""Web views для уведомлений (Phase 2)."""

from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.decorators import permission_required

from .models import Notification


@permission_required("notification:read")
def notification_list(request):
    notifications = Notification.objects.filter(user=request.user).order_by("-created_at")[:100]
    unread_count = Notification.objects.filter(user=request.user, is_read=False).count()

    return render(request, "notifications/list.html", {
        "notifications": notifications,
        "unread_count": unread_count,
    })


@require_POST
@permission_required("notification:write")
def mark_read(request, pk):
    Notification.objects.filter(pk=pk, user=request.user).update(is_read=True)
    return redirect("notification_list")


@require_POST
@permission_required("notification:write")
def mark_all_read(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return redirect("notification_list")
