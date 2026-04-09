from rest_framework.permissions import BasePermission

from .middleware import load_tenant


class TenantPermission(BasePermission):
    """
    Загружает tenant для DRF views (JWT auth) и проверяет maintenance_mode (§9.2).
    Добавлен в DEFAULT_PERMISSION_CLASSES — работает для всех API endpoints.
    """

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return True  # Пропускаем — IsAuthenticated разберётся

        tenant = load_tenant(request)

        if tenant and tenant.maintenance_mode:
            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                from rest_framework.exceptions import APIException

                class ServiceUnavailable(APIException):
                    status_code = 503
                    default_detail = "Система на техническом обслуживании. Запись временно недоступна."

                raise ServiceUnavailable()

        return True


class IsAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role == "admin"


class IsVet(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "vet")


class IsZootech(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "zootech")


class IsViewer(BasePermission):
    """Любой аутентифицированный пользователь с постоянной ролью может читать."""

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in (
            "admin", "vet", "zootech", "viewer",
        )


class IsSupport(BasePermission):
    """Support: только health/logs, без данных животных (§5.3)."""

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "support")


class IsTenantUser(BasePermission):
    """Проверяет, что пользователь принадлежит текущему tenant."""

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if not hasattr(request, "tenant"):
            return False
        return request.user.tenant_id == request.tenant.id


# ---------------------------------------------------------------------------
# RBAC matrix helper (§5.2)
# ---------------------------------------------------------------------------
RBAC_MATRIX = {
    "animal:create": {"admin", "zootech"},
    "animal:read": {"admin", "vet", "zootech", "viewer"},
    "animal:update": {"admin", "zootech"},
    "animal:delete": {"admin", "zootech"},
    "animal:cull": {"admin", "zootech"},
    "vet_action:create": {"admin", "vet"},
    "vet_action:correct": {"admin", "vet"},
    "vet_drug:manage": {"admin", "vet"},
    "weighing:create": {"admin", "zootech"},
    "weighing:correct": {"admin", "zootech"},
    "transfer:create": {"admin", "zootech"},
    "species_event:create": {"admin", "zootech"},
    "report:export": {"admin", "vet", "zootech", "viewer"},
    "import:excel": {"admin", "zootech"},
    "user:manage": {"admin"},
    "tenant:settings": {"admin"},
    "license:view": {"admin"},
    "audit_log:view": {"admin"},
    "health:view": {"admin", "support"},
    "outbox:view": {"admin", "support"},
    "iot:manage": {"admin"},
    "cv:manage": {"admin"},
    "ml:manage": {"admin"},
}


def has_perm(user, action: str) -> bool:
    """Проверка права по RBAC-матрице."""
    allowed_roles = RBAC_MATRIX.get(action, set())
    return user.role in allowed_roles


class RBACPermission(BasePermission):
    """
    Использование во ViewSet:
        permission_classes = [RBACPermission]
        rbac_action = "animal:create"  # на уровне view
    Или через get_rbac_action() для action-specific контроля.
    """

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        action = getattr(view, "rbac_action", None)
        if action is None:
            action = getattr(view, "get_rbac_action", lambda: None)()
        if action is None:
            return True
        return has_perm(request.user, action)
