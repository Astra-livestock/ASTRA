from django.urls import path

from . import web_views

urlpatterns = [
    path("notifications/", web_views.notification_list, name="notification_list"),
    path("notifications/<uuid:pk>/read/", web_views.mark_read, name="notification_mark_read"),
    path("notifications/read-all/", web_views.mark_all_read, name="notification_mark_all_read"),
]
