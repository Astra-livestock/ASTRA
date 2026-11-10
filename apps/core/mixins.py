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
    Модель: все связи (FK) на объекты с полем tenant должны указывать на то же
    хозяйство, что и сама запись (.full-review A-12).

    Проверка выполняется и в clean() (формы, full_clean), и в save() — то есть
    при ЛЮБОЙ записи через ORM: сериализатор, форма, импорт, команда, сигнал.
    Список полей определяется автоматически; tenant_fk_fields оставлен для
    совместимости и может добавлять поля явно.
    """

    tenant_fk_fields = []

    def _tenant_fk_errors(self) -> dict:
        if not getattr(self, "tenant_id", None):
            return {}
        names = set(self.tenant_fk_fields)
        for field in self._meta.concrete_fields:
            if field.is_relation and field.name != "tenant" and _has_tenant_field(field.related_model):
                names.add(field.name)
        errors = {}
        for name in names:
            fk_id = getattr(self, f"{name}_id", None)
            if fk_id is None:
                continue
            field = self._meta.get_field(name)
            fk_tenant = (
                field.related_model._default_manager.filter(pk=fk_id).values_list("tenant_id", flat=True).first()
            )
            if fk_tenant is not None and fk_tenant != self.tenant_id:
                errors[name] = f"Объект «{name}» принадлежит другому хозяйству."
        return errors

    def clean(self):
        super().clean()
        errors = self._tenant_fk_errors()
        if errors:
            raise DjangoValidationError(errors)

    def save(self, *args, **kwargs):
        errors = self._tenant_fk_errors()
        if errors:
            raise DjangoValidationError(errors)
        super().save(*args, **kwargs)
