from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("iot/devices", views.IoTDeviceViewSet, basename="iot-devices")
router.register("iot/telemetry", views.TelemetryRecordViewSet, basename="iot-telemetry")

urlpatterns = [
    path("", include(router.urls)),
]
