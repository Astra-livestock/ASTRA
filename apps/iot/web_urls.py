from django.urls import path

from .web_views import device_detail, device_list

urlpatterns = [
    path("iot/devices/", device_list, name="iot_device_list"),
    path("iot/devices/<uuid:pk>/", device_detail, name="iot_device_detail"),
]
