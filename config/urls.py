from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    # API — Phase 0
    path("api/", include("apps.accounts.urls")),
    path("api/", include("apps.licensing.urls")),
    path("api/", include("apps.monitoring.urls")),
    # API — Phase 1
    path("api/", include("apps.core.urls")),
    path("api/", include("apps.events.urls")),
    # API — Phase 2
    path("api/", include("apps.veterinary.urls")),
    path("api/", include("apps.integration.urls")),
    path("api/", include("apps.notifications.urls")),
    path("api/", include("apps.analytics.urls")),
    # Web UI — auth
    path("", include("apps.accounts.web_urls")),
    # Web UI
    path("", include("apps.core.web_urls")),
    path("", include("apps.veterinary.web_urls")),
    path("", include("apps.analytics.web_urls")),
    path("", include("apps.notifications.web_urls")),
    path("", include("apps.integration.web_urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
