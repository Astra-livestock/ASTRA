from django.urls import path

from .views import EnabledFeaturesView, LicenseDetailView

urlpatterns = [
    path("license/", LicenseDetailView.as_view(), name="license-detail"),
    path("license/features/", EnabledFeaturesView.as_view(), name="license-features"),
]
