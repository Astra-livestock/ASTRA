"""Web UI URLs for apps.cameras."""
from django.urls import path

from . import web_views

app_name = "cameras"

urlpatterns = [
    path("cameras/", web_views.CameraListView.as_view(), name="list"),
    # «Создать demo-камеру» — POST-кнопка на странице списка. Идемпотентна.
    path(
        "cameras/ensure-demo/",
        web_views.EnsureDemoCameraView.as_view(),
        name="ensure_demo",
    ),
    path("cameras/capture/", web_views.CaptureView.as_view(), name="capture"),
    path("cameras/multi/", web_views.MultiCameraView.as_view(), name="multi"),
    path("cameras/recordings/", web_views.RecordingsListView.as_view(), name="recordings"),
    path(
        "cameras/recordings/<uuid:recording_id>/",
        web_views.RecordingDetailView.as_view(),
        name="recording_detail",
    ),
    path("cameras/models/", web_views.ModelRegistryView.as_view(), name="models"),
    path("cameras/point-clouds/", web_views.PointCloudListView.as_view(), name="point_clouds"),
    path(
        "cameras/sessions/<uuid:session_id>/",
        web_views.SessionDetailView.as_view(),
        name="session_detail",
    ),
    path(
        "cameras/captures/<uuid:capture_id>/file/",
        web_views.CaptureFileView.as_view(),
        name="capture_file",
    ),
    path(
        "cameras/point-clouds/<uuid:cloud_id>/file/",
        web_views.PointCloudFileView.as_view(),
        name="point_cloud_file",
    ),
]
