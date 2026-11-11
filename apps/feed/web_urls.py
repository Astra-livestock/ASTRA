from django.urls import path

from apps.feed import web_views

urlpatterns = [
    path("feed/", web_views.feed_dashboard, name="feed_dashboard"),

    # Виды кормов
    path("feed/items/", web_views.feed_item_list, name="feed_item_list"),
    path("feed/items/create/", web_views.feed_item_create, name="feed_item_create"),

    # Партии
    path("feed/batches/", web_views.feed_batch_list, name="feed_batch_list"),

    # Движения
    path("feed/movements/", web_views.feed_movement_list, name="feed_movement_list"),
    path("feed/purchase/", web_views.feed_purchase, name="feed_purchase"),
    path("feed/issue/", web_views.feed_issue, name="feed_issue"),
    path("feed/horizon/", web_views.feed_horizon, name="feed_horizon"),

    # Склады
    path("feed/warehouses/", web_views.feed_warehouse_list, name="feed_warehouse_list"),
    path("feed/warehouses/create/", web_views.feed_warehouse_create, name="feed_warehouse_create"),

    # Поставщики
    path("feed/suppliers/", web_views.feed_supplier_list, name="feed_supplier_list"),
    path("feed/suppliers/create/", web_views.feed_supplier_create, name="feed_supplier_create"),
    path("feed/suppliers/<uuid:pk>/", web_views.feed_supplier_detail, name="feed_supplier_detail"),
    path("feed/suppliers/<uuid:pk>/edit/", web_views.feed_supplier_update, name="feed_supplier_update"),
]
