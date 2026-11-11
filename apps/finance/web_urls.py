from django.urls import path

from apps.finance import web_views

urlpatterns = [
    path("finance/", web_views.finance_dashboard, name="finance_dashboard"),
    path("finance/costs/", web_views.cost_entry_list, name="cost_entry_list"),
    path("finance/costs/create/", web_views.cost_entry_create, name="cost_entry_create"),
    path("finance/costs/<uuid:pk>/correct/", web_views.cost_correction, name="cost_correction"),
    path("finance/revenue/", web_views.revenue_entry_list, name="revenue_entry_list"),
    path("finance/revenue/create/", web_views.revenue_entry_create, name="revenue_entry_create"),
    path("finance/batches/", web_views.batch_list, name="batch_list"),
    path("finance/batches/create/", web_views.batch_create, name="batch_create"),
    path("finance/batches/<uuid:pk>/", web_views.batch_detail, name="batch_detail"),
    path("finance/calc/", web_views.cost_calculator, name="cost_calculator"),
]
