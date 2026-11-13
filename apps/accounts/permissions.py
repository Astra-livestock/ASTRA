from django.utils.translation import gettext, gettext_lazy
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS, BasePermission

from .middleware import load_tenant


class MaintenanceMode(APIException):
    """503 в режиме обслуживания хозяйства (тот же текст, что у web-middleware)."""

    status_code = 503
    default_detail = gettext_lazy("Система на техническом обслуживании. Запись временно недоступна.")
    default_code = "maintenance"


class TenantPermission(BasePermission):
    """
    Загружает tenant для DRF views (JWT auth) и проверяет maintenance_mode (§9.2).
    Добавлен в DEFAULT_PERMISSION_CLASSES — работает для всех API endpoints.
    """

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return True  # Пропускаем — IsAuthenticated разберётся

        tenant = load_tenant(request)

        if request.user.tenant_id and (tenant is None or not tenant.is_active):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(gettext("Хозяйство отключено. Обратитесь к поставщику системы."))

        if tenant and tenant.maintenance_mode and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            raise MaintenanceMode()

        return True


# ---------------------------------------------------------------------------
# RBAC matrix (§5.2 архитектуры v4.5)
# ---------------------------------------------------------------------------
# Права — строки «ресурс:действие»: read — GET/HEAD/OPTIONS; write — POST/PUT/
# PATCH/DELETE; correct — POST /{id}/correct/ и /{id}/cancel/ событий;
# manage/settings/export — отдельные функции. Таблица ролей и сопоставление с
# документом — docs/ARCHITECTURE.md, «Роли и права».
# Права модулей хозяйства: камеры и CV, IoT, корма, рационы, финансы, гос-системы СНГ
_CAMERA_CV = {"camera:read", "camera:write", "cv:read", "cv:write"}
# Регистрация камер, реестр моделей, лаборатория CV (датасеты, обучение, дообучение)
_CV_ADMIN = {"camera:manage", "cv:manage", "cv_lab:read", "cv_lab:write"}
_IOT = {"iot:read", "iot:write", "telemetry:read"}
_FARM_ECONOMY = {
    "feed:read", "feed:write", "ration:read", "ration:write",
    "finance:read", "finance:write", "cis:read", "cis:write", "cis:export",
}

_ADMIN_CORE = {
    "animal:read", "animal:write", "animal:cull", "animal:delete",
    "vet:read", "vet:write", "vet:correct",
    "weighing:read", "weighing:write", "weighing:correct",
    "transfer:read", "transfer:write", "transfer:correct",
    "species:read", "species:write",
    "report:read", "report:export",
    "import:excel",
    "user:manage", "tenant:settings",
    "audit:read", "health:read",
    "outbox:read", "sync:read", "sync:write",
    "identifier:read", "identifier:write",
    "breed:read", "breed:write",
    "notification:read", "notification:write",
    "notification_rule:read", "notification_rule:write",
    "attachment:read", "attachment:write",
    "scan:read", "scan:write",
}

RBAC_MATRIX: dict[str, set[str] | None] = {
    # ЕДИНСТВЕННЫЙ источник прав: им пользуются и API (RBACPermission), и
    # web (@permission_required), и меню (контекст rbac). Раньше web проверял
    # роли отдельным списком, и модели разошлись (.full-review A-H5).
    "admin": _ADMIN_CORE | _CAMERA_CV | _CV_ADMIN | _IOT | _FARM_ECONOMY,
    # Владелец хозяйства: все функции, кроме технической поддержки сервера
    "owner": (_ADMIN_CORE - {"health:read", "outbox:read", "sync:write"})
             | _CAMERA_CV | _CV_ADMIN | _IOT | _FARM_ECONOMY,
    "vet":     {
        "animal:read",
        "vet:read", "vet:write", "vet:correct",
        "weighing:read", "transfer:read",
        "species:read",
        "report:read", "report:export",
        # ветврач чипирует и биркует животных при обработке
        "identifier:read", "identifier:write",
        "breed:read",
        "notification:read", "notification:write",
        "attachment:read", "attachment:write",
        "scan:read", "scan:write",
        # данные камер и телеметрия — для оценки здоровья; корма — только чтение
        "camera:read", "cv:read", "iot:read", "telemetry:read", "feed:read", "ration:read",
    },
    "zootech": {
        "animal:read", "animal:write", "animal:cull",
        "weighing:read", "weighing:write", "weighing:correct",
        "transfer:read", "transfer:write", "transfer:correct",
        "species:read", "species:write",
        "report:read", "report:export",
        "import:excel",
        "identifier:read", "identifier:write",
        "breed:read", "breed:write",
        "vet:read",
        "notification:read", "notification:write",
        "attachment:read", "attachment:write",
        "scan:read", "scan:write",
        # зоотехник ведёт камеры и подсчёт, датчики IoT, корма и рационы
        # (лаборатория CV и обучение моделей — администратор и владелец)
        *_CAMERA_CV, *_IOT,
        "feed:read", "feed:write", "ration:read", "ration:write",
    },
    "accountant": {
        # бухгалтер: финансы, выгрузки в гос-системы, чтение поголовья и кормов
        "animal:read", "species:read", "breed:read",
        "weighing:read", "transfer:read",
        "report:read", "report:export",
        "identifier:read",
        "feed:read", "feed:write", "ration:read",
        "finance:read", "finance:write", "cis:read", "cis:write", "cis:export",
        "notification:read", "notification:write",
    },
    "viewer":  {
        "animal:read", "weighing:read", "transfer:read",
        "vet:read", "species:read",
        "report:read", "report:export",
        "identifier:read",
        "breed:read",
        "notification:read", "notification:write",
        "attachment:read",
        "scan:read",
        "camera:read", "cv:read", "iot:read", "telemetry:read",
    },
    "support": {
        "health:read", "outbox:read", "sync:read",
        "notification:read",
    },
    "temp_admin": None,  # = admin (полный доступ)
}


def permissions_for(user) -> frozenset:
    """Множество прав пользователя (для меню и проверок)."""
    if not user or not user.is_authenticated:
        return frozenset()
    role = getattr(user, "role", "") or ""
    if role == "temp_admin":
        return frozenset(RBAC_MATRIX["admin"] or ())
    return frozenset(RBAC_MATRIX.get(role) or ())


def user_has_permission(user, permission: str) -> bool:
    """Проверка права по RBAC-матрице."""
    if not user or not user.is_authenticated:
        return False
    role = getattr(user, "role", "") or ""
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
        elif request.method == "DELETE" and getattr(view, "delete_permission", None):
            perm = view.delete_permission
        elif getattr(view, "action", None) in ("correct", "cancel") and getattr(view, "correct_permission", None):
            perm = view.correct_permission
        else:
            perm = getattr(view, "write_permission", None)

        if perm is None:
            return False  # Если permission не задан — запрет по умолчанию

        return user_has_permission(request.user, perm)
