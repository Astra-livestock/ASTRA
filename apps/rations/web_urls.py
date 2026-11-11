from django.urls import path

from apps.rations import web_views

urlpatterns = [
    path("rations/", web_views.ration_list, name="ration_list"),
    path("rations/create/", web_views.ration_create, name="ration_create"),
    path("rations/<uuid:pk>/", web_views.ration_detail, name="ration_detail"),
    path("rations/<uuid:pk>/lines/add/", web_views.ration_line_add, name="ration_line_add"),
    path("rations/assign/", web_views.ration_assign, name="ration_assign"),
    path("rations/assignments/", web_views.ration_assign_list, name="ration_assign_list"),
    path("rations/assignments/<uuid:assignment_pk>/feed/", web_views.feeding_create, name="feeding_create"),
    path("rations/feedings/report/", web_views.feeding_report, name="feeding_report"),
]
