from django.urls import path

from . import views

urlpatterns = [
    path("analytics/herd/", views.HerdCompositionView.as_view(), name="api_herd_composition"),
    path("analytics/weights/", views.WeightAnalyticsView.as_view(), name="api_weight_analytics"),
    path("analytics/events/", views.EventsAnalyticsView.as_view(), name="api_events_analytics"),
    path("analytics/groups/", views.GroupOccupancyView.as_view(), name="api_group_occupancy"),
]
