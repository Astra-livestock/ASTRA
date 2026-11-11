from django.urls import path

from apps.cis import web_views

urlpatterns = [
    path("cis/", web_views.cis_dashboard, name="cis_dashboard"),
    path("cis/exports/", web_views.export_list, name="cis_export_list"),
    path("cis/exports/create/", web_views.export_create, name="cis_export_create"),
    path("cis/exports/<uuid:pk>/download/", web_views.export_download, name="cis_export_download"),
    path("cis/exports/<uuid:pk>/submitted/", web_views.export_mark_submitted, name="cis_export_submitted"),
]
