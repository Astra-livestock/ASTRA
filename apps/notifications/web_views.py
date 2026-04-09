"""Web views для уведомлений (Phase 2)."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .models import Notification


@login_required
def notification_list(request):
    notifications = Notification.objects.filter(user=request.user).order_by("-created_at")[:100]
    unread_count = Notification.objects.filter(user=request.user, is_read=False).count()

    return render(request, "notifications/list.html", {
        "notifications": notifications,
        "unread_count": unread_count,
    })


@login_required
def mark_read(request, pk):
    Notification.objects.filter(pk=pk, user=request.user).update(is_read=True)
    return redirect("notification_list")


@login_required
def mark_all_read(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return redirect("notification_list")
