from django.urls import path

from .views import HealthCheckView, LivenessView

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="health-check"),
    path("livez/", LivenessView.as_view(), name="liveness"),
]
