from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.cis import views

router = DefaultRouter()
router.register("country-profiles", views.CountryProfileViewSet, basename="country-profiles")
router.register("cis-export-jobs", views.GovExportJobViewSet, basename="cis-export-jobs")

urlpatterns = [
    path("", include(router.urls)),
]
