import structlog
from django.utils import timezone

from .models import License

logger = structlog.get_logger(__name__)


def feature_enabled(tenant, feature: str) -> bool:
    """
    Двухуровневый feature-gating (§3.1).

    Модуль доступен ТОЛЬКО если он одновременно:
    1. Разрешён лицензией (License.features)
    2. Включён в настройках тенанта (Tenant.species_modules)
    """
    try:
        lic = License.objects.get(
            tenant=tenant,
            is_active=True,
            expires_at__gt=timezone.now(),
        )
    except License.DoesNotExist:
        logger.warning("no_active_license", tenant_id=str(tenant.id))
        return False

    if feature not in lic.features:
        return False

    return feature in tenant.species_modules


def get_enabled_features(tenant) -> list[str]:
    """Возвращает список модулей, прошедших двухуровневую проверку."""
    try:
        lic = License.objects.get(
            tenant=tenant,
            is_active=True,
            expires_at__gt=timezone.now(),
        )
    except License.DoesNotExist:
        return []

    return [f for f in lic.features if f in tenant.species_modules]
