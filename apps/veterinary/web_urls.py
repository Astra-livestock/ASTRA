from django.urls import path

from . import web_views

urlpatterns = [
    path("vet/", web_views.vet_action_list, name="vet_action_list"),
    path("vet/create/", web_views.vet_action_create, name="vet_action_create"),
    path("vet/<uuid:pk>/", web_views.vet_action_detail, name="vet_action_detail"),
    path("vet/drugs/", web_views.drug_list, name="drug_list"),
    path("vet/drugs/create/", web_views.drug_create, name="drug_create"),
    path("vet/schedule/", web_views.schedule_list, name="schedule_list"),
    path("vet/schedule/create/", web_views.schedule_create, name="schedule_create"),
]
