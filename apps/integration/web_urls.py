from django.urls import path

from . import web_views

urlpatterns = [
    path("sync/outbox/", web_views.outbox_list, name="outbox_list"),
    path("sync/outbox/<uuid:pk>/retry/", web_views.outbox_retry_view, name="outbox_retry"),
    path("sync/outbox/<uuid:pk>/resolve/", web_views.outbox_resolve_manual_view, name="outbox_resolve_manual"),
    path(
        "sync/reconciliation/<uuid:pk>/resolve/",
        web_views.reconciliation_resolve_view, name="reconciliation_resolve",
    ),
    path("sync/conflicts/", web_views.conflict_list, name="conflict_list"),
    path("sync/conflicts/<uuid:pk>/resolve/", web_views.conflict_resolve, name="conflict_resolve"),
]
