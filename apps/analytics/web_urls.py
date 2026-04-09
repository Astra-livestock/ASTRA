from django.urls import path

from . import web_views

urlpatterns = [
    path("analytics/", web_views.analytics_dashboard, name="analytics_dashboard"),
    path("analytics/pdf/animal/<uuid:pk>/", web_views.pdf_animal_card, name="pdf_animal_card"),
    path("analytics/pdf/herd/", web_views.pdf_herd_report, name="pdf_herd_report"),
]
