import structlog
from django.http import JsonResponse
from django.utils.translation import gettext

from .models import Tenant

logger = structlog.get_logger(__name__)


class TenantMiddleware:
    """
    Tenant isolation + maintenance_mode (§9.2).

    Для session-based auth (Django admin): загружает tenant из request.user.
    Для JWT/DRF: устанавливает request.tenant = None, дальнейшая загрузка
    происходит через TenantFromAuthMixin на уровне DRF view.
    """

    EXEMPT_PREFIXES = (
        "/api/auth/",
        "/api/health/",
        "/accounts/",
        "/admin/",
        "/static/",
        "/media/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.tenant = None

        if any(request.path.startswith(p) for p in self.EXEMPT_PREFIXES):
            return self.get_response(request)

        # Session-based auth (admin panel) — user already set by AuthenticationMiddleware
        user = getattr(request, "user", None)
        if user and user.is_authenticated and user.tenant_id:
            tenant = Tenant.objects.filter(pk=user.tenant_id).first()
            # Хозяйство удалено или отключено вендором — доступ закрыт
            # (раньше удалённое хозяйство молча снимало режим обслуживания — M13)
            if tenant is None or not tenant.is_active:
                from django.contrib.auth import logout

                logout(request)
                return self._reply(request, 403, gettext("Хозяйство отключено. Обратитесь к поставщику системы."))
            request.tenant = tenant

            if tenant.maintenance_mode and request.method in ("POST", "PUT", "PATCH", "DELETE"):
                return self._reply(request, 503, gettext("Система на техническом обслуживании. Запись временно недоступна."))

        return self.get_response(request)

    @staticmethod
    def _reply(request, status, message):
        """JSON для API, HTML-страница для браузера (раньше HTML-формам отдавался JSON)."""
        if request.path.startswith("/api/"):
            return JsonResponse({"detail": message}, status=status)
        from django.shortcuts import render

        return render(request, "service_message.html", {"message": message}, status=status)


def load_tenant(request):
    """Загружает tenant из аутентифицированного пользователя (для DRF views)."""
    if getattr(request, "tenant", None):
        return request.tenant

    user = getattr(request, "user", None)
    if user and user.is_authenticated and user.tenant_id:
        try:
            tenant = Tenant.objects.get(pk=user.tenant_id)
            request.tenant = tenant
            return tenant
        except Tenant.DoesNotExist:
            logger.warning("tenant_not_found", tenant_id=str(user.tenant_id))
    return None
