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


# Видовой модуль → коды видов (Species.code), которые он открывает
MODULE_SPECIES = {
    "species_mrs": ("sheep", "goat"),
    "species_cattle_dairy": ("cattle_dairy",),
    "species_cattle_beef": ("cattle_beef",),
    "species_equine": ("horse",),
}


def enabled_species_modules(tenant) -> list[str] | None:
    """
    Модули, доступные хозяйству (.full-review A-16, D-M4):
      * лицензия есть → пересечение License.features и Tenant.species_modules;
      * лицензии нет (самостоятельная установка) → Tenant.species_modules;
      * модули не выбраны → None (без ограничений, как до введения модулей).
    """
    modules = list(tenant.species_modules or [])
    if not modules:
        return None
    lic = License.objects.filter(tenant=tenant, is_active=True, expires_at__gt=timezone.now()).first()
    if lic is not None:
        modules = [m for m in modules if m in (lic.features or [])]
    return modules


def allowed_species_codes(tenant) -> set[str] | None:
    """Коды видов, которые хозяйство может вести; None — без ограничений."""
    modules = enabled_species_modules(tenant)
    if modules is None:
        return None
    return {code for m in modules for code in MODULE_SPECIES.get(m, ())}


def species_queryset_for(tenant):
    from apps.core.models import Species

    codes = allowed_species_codes(tenant) if tenant else None
    qs = Species.objects.all()
    return qs if codes is None else qs.filter(code__in=codes)
