from django.urls import path

from . import web_views

urlpatterns = [
    path("sync/conflicts/", web_views.conflict_list, name="conflict_list"),
    path("sync/conflicts/<uuid:pk>/resolve/", web_views.conflict_resolve, name="conflict_resolve"),
]
