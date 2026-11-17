"""
Миксины для tenant-safe сериализаторов и моделей.
"""
from typing import Any, ClassVar

from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.utils.translation import gettext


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
    заполнять) и оставлен для совместимости
    и для моделей, заданных строкой.

    Fail-closed: если у пользователя нет хозяйства, все такие поля получают
    пустой queryset.

    Дополнительно save() вызывает model.full_clean() (cross-FK проверки
    TenantFKValidationMixin).
    """

    tenant_filtered_fields: ClassVar[dict[str, object]] = {}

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
            queryset = getattr(field, "queryset", None)
            model = explicit.get(name) or (queryset.model if queryset is not None else None)
            if model is None or not _has_tenant_field(model):
                continue
            base = model._default_manager.all() if queryset is None else queryset
            if getattr(model, "tenant_shared", False):
                # общие записи (tenant пуст) видны всем хозяйствам, например базовые CV-модели
                shared = Q(tenant__isnull=True)
                field.queryset = base.filter(shared | Q(tenant_id=tenant_id)) if tenant_id else base.filter(shared)
            else:
                field.queryset = base.filter(tenant_id=tenant_id) if tenant_id else base.none()

    @staticmethod
    def _resolve_model(model_ref):
        """Resolve model class from string 'app_label.ModelName' or direct class."""
        if isinstance(model_ref, str):
            from django.apps import apps
            return apps.get_model(model_ref)
        return model_ref

    # --- «проверить, затем сохранить» -------------------
    # Раньше full_clean() вызывался ПОСЛЕ save(): запись откатывалась, но
    # загруженный файл уже лежал на диске, а побочные эффекты (сигналы) успевали
    # сработать. Теперь модель проверяется до записи.

    def _validate_instance(self, instance):
        from rest_framework import serializers as drf_serializers

        try:
            # ограничения БД (UNIQUE и т.п.) проверяет сама БД; здесь — поля,
            # валидаторы и clean() модели (в т.ч. согласованность хозяйства)
            instance.full_clean(validate_unique=False, validate_constraints=False)
        except DjangoValidationError as exc:
            # full_clean() всегда собирает ошибки в словарь (общие — под __all__)
            raise drf_serializers.ValidationError(exc.message_dict) from exc

    # Связей «многие-ко-многим» в моделях нет, поэтому create/update без
    # обработки M2M (как в ModelSerializer, но с проверкой до записи).
    def create(self, validated_data):
        instance = self.Meta.model(**validated_data)
        self._validate_instance(instance)
        instance.save()
        return instance

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        self._validate_instance(instance)
        instance.save()
        return instance


class TenantFKValidationMixin:
    """
    Модель: все связи (FK) на объекты с полем tenant должны указывать на то же
    хозяйство, что и сама запись.

    Проверка выполняется и в clean() (формы, full_clean), и в save() — то есть
    при ЛЮБОЙ записи через ORM: сериализатор, форма, импорт, команда, сигнал.
    Список полей определяется автоматически; tenant_fk_fields оставлен для
    совместимости и может добавлять поля явно.
    """

    tenant_fk_fields: ClassVar[list[str]] = []
    # Атрибуты модели, к которой подмешивается миксин (для проверки типов)
    _meta: Any
    tenant_id: Any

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
                errors[name] = gettext('Объект «{name}» принадлежит другому хозяйству.').format(name=name)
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
