from rest_framework.permissions import BasePermission, SAFE_METHODS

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


# ---------------------------------------------------------------------------
# RBAC matrix (§5.2 архитектуры v4.5)
# ---------------------------------------------------------------------------
RBAC_MATRIX = {
    "admin":   {
        "animal:read", "animal:write", "animal:cull",
        "vet:read", "vet:write", "vet:correct",
        "weighing:read", "weighing:write", "weighing:correct",
        "transfer:read", "transfer:write",
        "species:read", "species:write",
        "report:read", "report:export",
        "import:excel",
        "user:manage", "tenant:settings",
        "audit:read", "health:read",
        "outbox:read", "sync:read",
        "identifier:read", "identifier:write",
        "breed:read", "breed:write",
        "notification:read", "notification:write",
        "notification_rule:read", "notification_rule:write",
        "attachment:read", "attachment:write",
        "scan:read", "scan:write",
    },
    "vet":     {
        "animal:read",
        "vet:read", "vet:write", "vet:correct",
        "weighing:read", "transfer:read",
        "species:read",
        "report:read", "report:export",
        "identifier:read",
        "breed:read",
        "notification:read", "notification:write",
        "attachment:read", "attachment:write",
        "scan:read", "scan:write",
    },
    "zootech": {
        "animal:read", "animal:write", "animal:cull",
        "weighing:read", "weighing:write", "weighing:correct",
        "transfer:read", "transfer:write",
        "species:read", "species:write",
        "report:read", "report:export",
        "import:excel",
        "identifier:read", "identifier:write",
        "breed:read", "breed:write",
        "vet:read",
        "notification:read", "notification:write",
        "attachment:read", "attachment:write",
        "scan:read", "scan:write",
    },
    "viewer":  {
        "animal:read", "weighing:read", "transfer:read",
        "vet:read", "species:read",
        "report:read", "report:export",
        "identifier:read",
        "breed:read",
        "notification:read", "notification:write",
        "attachment:read",
    },
    "support": {
        "health:read", "outbox:read", "sync:read",
        "notification:read",
    },
    "temp_admin": None,  # = admin (полный доступ)
}


def user_has_permission(user, permission: str) -> bool:
    """Проверка права по RBAC-матрице."""
    if not user or not user.is_authenticated:
        return False
    role = getattr(user, "role", None)
    if role == "temp_admin":
        return True
    perms = RBAC_MATRIX.get(role, set())
    return permission in perms if perms else False


class RBACPermission(BasePermission):
    """
    RBAC enforcement для ViewSets (§5.2).

    Использование:
        class AnimalViewSet(ModelViewSet):
            permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
            read_permission = "animal:read"
            write_permission = "animal:write"
    """

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False

        if request.method in SAFE_METHODS:
            perm = getattr(view, "read_permission", None)
        else:
            perm = getattr(view, "write_permission", None)

        if perm is None:
            return False  # Если permission не задан — запрет по умолчанию

        return user_has_permission(request.user, perm)


# ---------------------------------------------------------------------------
# Простые role-based permissions (обратная совместимость)
# ---------------------------------------------------------------------------
class IsAdmin(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "temp_admin")


class IsVet(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "vet", "temp_admin")


class IsZootech(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "zootech", "temp_admin")


class IsViewer(BasePermission):
    """Любой аутентифицированный пользователь с постоянной ролью может читать."""

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in (
            "admin", "vet", "zootech", "viewer", "temp_admin",
        )


class IsSupport(BasePermission):
    """Support: только health/logs, без данных животных (§5.3)."""

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in ("admin", "support", "temp_admin")


class IsTenantUser(BasePermission):
    """Проверяет, что пользователь принадлежит текущему tenant."""

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if not hasattr(request, "tenant"):
            return False
        return request.user.tenant_id == request.tenant.id
