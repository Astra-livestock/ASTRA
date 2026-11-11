"""URLs apps.cameras (API)."""
from django.urls import path
from rest_framework.routers import DefaultRouter

from . import streaming, views

router = DefaultRouter()
router.register(r"cameras", views.CameraDeviceViewSet, basename="camera")
router.register(r"camera-sessions", views.CameraSessionViewSet, basename="camera-session")
router.register(r"captures", views.CaptureViewSet, basename="capture")
router.register(r"point-clouds", views.PointCloudViewSet, basename="point-cloud")
router.register(r"recordings", views.RecordingSessionViewSet, basename="recording")
router.register(r"multi-camera-sessions", views.MultiCameraSessionViewSet, basename="multi-camera-session")

agent_urls = [
    path("agent/cameras/<uuid:device_id>/heartbeat/", views.AgentHeartbeatView.as_view(), name="agent-heartbeat"),
    path("agent/discovery/", views.AgentDiscoveryView.as_view(), name="agent-discovery"),
]

# Real-time streaming (SSE / MJPEG). Не через router — нужны кастомные content-types.
streaming_urls = [
    path(
        "cameras/<uuid:camera_id>/preview-mjpeg/",
        streaming.CameraMjpegPreviewView.as_view(),
        name="camera-preview-mjpeg",
    ),
    path(
        "cameras/<uuid:camera_id>/status-stream/",
        streaming.CameraStatusSseView.as_view(),
        name="camera-status-sse",
    ),
    path(
        "recordings/<uuid:recording_id>/stream/",
        streaming.RecordingSseView.as_view(),
        name="recording-stream-sse",
    ),
    path(
        "multi-camera-sessions/<uuid:multi_id>/stream/",
        streaming.MultiCameraSseView.as_view(),
        name="multi-camera-stream-sse",
    ),
]

urlpatterns = router.urls + agent_urls + streaming_urls
