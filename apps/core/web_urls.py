from django.urls import path

from . import web_views

urlpatterns = [
    # Dashboard
    path("", web_views.dashboard, name="dashboard"),
    # PWA — мобильный сканер
    path("m/scan/", web_views.pwa_scan, name="pwa_scan"),
    path("m/lookup/", web_views.pwa_lookup, name="pwa_lookup"),
    path("sw.js", web_views.pwa_service_worker, name="pwa_sw"),
    # Animals
    path("animals/", web_views.animal_list, name="animal_list"),
    path("animals/autocomplete/", web_views.animal_autocomplete, name="animal_autocomplete"),
    path("animals/create/", web_views.animal_create, name="animal_create"),
    path("animals/<uuid:pk>/", web_views.animal_detail, name="animal_detail"),
    path("animals/<uuid:pk>/edit/", web_views.animal_edit, name="animal_edit"),
    # Attachments
    path(
        "animals/<uuid:animal_pk>/attachments/upload/",
        web_views.attachment_upload,
        name="attachment_upload",
    ),
    path(
        "attachments/<uuid:pk>/delete/",
        web_views.attachment_delete,
        name="attachment_delete",
    ),
    # AnimalIdentifier
    path(
        "animals/<uuid:animal_pk>/identifiers/create/",
        web_views.identifier_create,
        name="identifier_create",
    ),
    path(
        "identifiers/<uuid:pk>/deactivate/",
        web_views.identifier_deactivate,
        name="identifier_deactivate",
    ),
    # Groups
    path("groups/", web_views.group_list, name="group_list"),
    path("groups/create/", web_views.group_create, name="group_create"),
    # Breeds
    path("breeds/", web_views.breed_list, name="breed_list"),
    path("breeds/create/", web_views.breed_create, name="breed_create"),
    # Events (web)
    path("weighings/", web_views.weighing_list, name="weighing_list"),
    path("weighings/create/", web_views.weighing_create, name="weighing_create"),
    path("transfers/", web_views.transfer_list, name="transfer_list"),
    path("transfers/create/", web_views.transfer_create, name="transfer_create"),
    # Import / Export
    path("import/", web_views.import_animals, name="import_animals"),
    path("import/status/<str:task_key>/", web_views.import_status, name="import_status"),
    path("export/", web_views.export_animals, name="export_animals"),
    path("export/file/", web_views.export_animals_file, name="export_animals_file"),
    # СЕЛЭКС
    path("seleks/export/", web_views.export_seleks, name="export_seleks"),
    path("seleks/import/", web_views.import_seleks, name="import_seleks"),
]
