from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from django.views.i18n import JavaScriptCatalog, set_language
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerSplitView

from apps.core.media_views import protected_media

urlpatterns = [
    # Пользовательские файлы — только с проверкой прав (apps/core/media_views.py)
    re_path(r"^media/(?P<path>.+)$", protected_media, name="protected_media"),
    path("admin/", admin.site.urls),
    # Браузеры сами запрашивают /favicon.ico — отдаём иконку приложения
    path("favicon.ico", RedirectView.as_view(url="/static/pwa/icon-192.svg", permanent=True)),
    # Язык интерфейса: POST с полем language (переключатель в меню), каталог строк для JS
    path("i18n/setlang/", set_language, name="set_language"),
    path("jsi18n/", JavaScriptCatalog.as_view(), name="javascript-catalog"),
    # OpenAPI-схема и Swagger UI (после входа)
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("api/docs/", SpectacularSwaggerSplitView.as_view(url_name="api-schema"), name="api-docs"),
    # API — учёт
    path("api/", include("apps.accounts.urls")),
    path("api/", include("apps.licensing.urls")),
    path("api/", include("apps.monitoring.urls")),
    # API — интеграции
    path("api/", include("apps.core.urls")),
    path("api/", include("apps.events.urls")),
    # API — аналитика
    path("api/", include("apps.veterinary.urls")),
    path("api/", include("apps.integration.urls")),
    path("api/", include("apps.notifications.urls")),
    path("api/", include("apps.analytics.urls")),
    path("api/", include("apps.cameras.urls")),
    path("api/", include("apps.cv.urls")),
    path("api/", include("apps.cv_lab.urls")),
    path("api/", include("apps.iot.urls")),
    path("api/", include("apps.feed.urls")),
    path("api/", include("apps.rations.urls")),
    path("api/", include("apps.finance.urls")),
    path("api/", include("apps.cis.urls")),
    # Web UI — auth
    path("", include("apps.accounts.web_urls")),
    # Web UI
    path("", include("apps.core.web_urls")),
    path("", include("apps.veterinary.web_urls")),
    path("", include("apps.analytics.web_urls")),
    path("", include("apps.notifications.web_urls")),
    path("", include("apps.integration.web_urls")),
    path("", include("apps.cameras.web_urls")),
    path("", include("apps.cv.web_urls")),
    path("", include("apps.cv_lab.web_urls")),
    path("", include("apps.iot.web_urls")),
    path("", include("apps.feed.web_urls")),
    path("", include("apps.rations.web_urls")),
    path("", include("apps.finance.web_urls")),
    path("", include("apps.cis.web_urls")),
]
