"""Web URLs apps.cv_lab. Префикс — `/cv/lab/`. Namespace — `cv_lab`."""
from django.urls import path

from . import web_views

app_name = "cv_lab"

urlpatterns = [
    path("cv/lab/", web_views.LabHomeView.as_view(), name="home"),
    path("cv/lab/sessions/", web_views.LabSessionListView.as_view(), name="session_list"),
    path("cv/lab/sessions/<uuid:pk>/", web_views.LabSessionDetailView.as_view(), name="session_detail"),
    # Этап 2 — датасеты
    path("cv/lab/datasets/", web_views.DatasetListView.as_view(), name="dataset_list"),
    path("cv/lab/datasets/<uuid:pk>/", web_views.DatasetDetailView.as_view(), name="dataset_detail"),
    path(
        "cv/lab/datasets/<uuid:pk>/annotator/<uuid:item_id>/",
        web_views.DatasetAnnotatorView.as_view(),
        name="dataset_annotator",
    ),
    # Этап 3 — прогоны
    path("cv/lab/runs/", web_views.RunListView.as_view(), name="run_list"),
    path("cv/lab/runs/compare/", web_views.RunCompareView.as_view(), name="run_compare"),
    path("cv/lab/runs/<uuid:pk>/", web_views.RunDetailView.as_view(), name="run_detail"),
    # Этап 5 — live
    path("cv/lab/live/", web_views.LiveListView.as_view(), name="live_list"),
    path("cv/lab/live/<uuid:pk>/", web_views.LiveDetailView.as_view(), name="live_detail"),
    # Этап 7 — дообучение
    path("cv/lab/training/", web_views.TrainingListView.as_view(), name="training_list"),
    path("cv/lab/training/<uuid:pk>/", web_views.TrainingDetailView.as_view(), name="training_detail"),
]
