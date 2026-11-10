"""
Миксины для tenant-safe сериализаторов и моделей.
"""
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError


def _has_tenant_field(model) -> bool:
    try:
        model._meta.get_field("tenant")
    except FieldDoesNotExist:
        return False
    return True


class TenantFilteredSerializerMixin:
    """
    Изоляция хозяйств для DRF-сериализаторов.

    Каждое поле-связь (FK / M2M), чья модель имеет поле ``tenant``,
    автоматически ограничивается хозяйством текущего пользователя: UUID
    объекта чужого хозяйства → 400 «объект не существует». Явный список
    ``tenant_filtered_fields`` больше не обязателен (раньше его забывали
    заполнять — см. .full-review, A-C1/Q-C1) и оставлен для совместимости
    и для моделей, заданных строкой.

    Fail-closed: если у пользователя нет хозяйства, все такие поля получают
    пустой queryset.

    Дополнительно save() вызывает model.full_clean() (cross-FK проверки
    TenantFKValidationMixin).
    """

    tenant_filtered_fields = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is None or not hasattr(request, "user"):
            return
        tenant_id = getattr(request.user, "tenant_id", None)

        explicit = {
            name: self._resolve_model(ref) for name, ref in self.tenant_filtered_fields.items()
        }
        for name, field in self.fields.items():
            if field.read_only:
                continue
            target = getattr(field, "child_relation", field)  # M2M → ManyRelatedField
            queryset = getattr(target, "queryset", None)
            model = explicit.get(name) or (queryset.model if queryset is not None else None)
            if model is None or not _has_tenant_field(model):
                continue
            base = model._default_manager.all() if queryset is None else queryset
            target.queryset = base.filter(tenant_id=tenant_id) if tenant_id else base.none()

    @staticmethod
    def _resolve_model(model_ref):
        """Resolve model class from string 'app_label.ModelName' or direct class."""
        if isinstance(model_ref, str):
            from django.apps import apps
            return apps.get_model(model_ref)
        return model_ref

    def save(self, **kwargs):
        """
        Гарантированно вызывает model.full_clean() после сохранения.
        Атомарная транзакция: при ошибке валидации запись откатывается.
        Без этого Django не дёргает clean() для DRF-flow → cross-FK
        проверки в TenantFKValidationMixin молча игнорируются.
        """
        from django.db import transaction
        from rest_framework import serializers as drf_serializers

        with transaction.atomic():
            instance = super().save(**kwargs)
            try:
                instance.full_clean(validate_unique=False)
            except DjangoValidationError as exc:
                if hasattr(exc, "message_dict"):
                    raise drf_serializers.ValidationError(exc.message_dict)
                raise drf_serializers.ValidationError(exc.messages)
        return instance


class TenantFKValidationMixin:
    """
    Model mixin: валидация cross-FK по tenant в clean().

    Использование:
        class TransferRecord(TenantFKValidationMixin, BaseEvent):
            tenant_fk_fields = ["animal", "from_group", "to_group"]
    """

    tenant_fk_fields = []

    def clean(self):
        super().clean()
        if not self.tenant_id:
            return
        errors = {}
        for field_name in self.tenant_fk_fields:
            fk_id = getattr(self, f"{field_name}_id", None)
            if fk_id is None:
                continue
            fk_obj = getattr(self, field_name, None)
            if fk_obj is None:
                continue
            fk_tenant = getattr(fk_obj, "tenant_id", None)
            if fk_tenant is not None and fk_tenant != self.tenant_id:
                errors[field_name] = (
                    f"Объект «{field_name}» принадлежит другому хозяйству."
                )
        if errors:
            raise DjangoValidationError(errors)
