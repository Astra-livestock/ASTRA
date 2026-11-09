"""Web views для уведомлений (Phase 2)."""

from django.shortcuts import redirect, render

from apps.accounts.decorators import role_required

from .models import Notification


@role_required("admin", "vet", "zootech", "viewer")
def notification_list(request):
    notifications = Notification.objects.filter(user=request.user).order_by("-created_at")[:100]
    unread_count = Notification.objects.filter(user=request.user, is_read=False).count()

    return render(request, "notifications/list.html", {
        "notifications": notifications,
        "unread_count": unread_count,
    })


@role_required("admin", "vet", "zootech", "viewer")
def mark_read(request, pk):
    Notification.objects.filter(pk=pk, user=request.user).update(is_read=True)
    return redirect("notification_list")


@role_required("admin", "vet", "zootech", "viewer")
def mark_all_read(request):
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return redirect("notification_list")
