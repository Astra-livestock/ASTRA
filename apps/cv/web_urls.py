"""Web UI URLs для apps.cv."""
from django.urls import path

from . import web_views

app_name = "cv"

urlpatterns = [
    path("counting/", web_views.CountingListView.as_view(), name="counting"),
    path("counting/<uuid:session_id>/", web_views.CountingDetailView.as_view(), name="counting_detail"),
    path("health/", web_views.HealthListView.as_view(), name="health"),
    path("history/", web_views.HistoryView.as_view(), name="history"),
    # Загрузка видео для тестирования моделей.
    path("video-upload/", web_views.VideoUploadListView.as_view(), name="video_upload"),
    path("video-upload/<uuid:video_id>/", web_views.VideoProcessingView.as_view(), name="video_processing"),
    # Спорные кадры (active learning).
    path("difficult-frames/", web_views.DifficultFramesView.as_view(), name="difficult_frames"),
]
