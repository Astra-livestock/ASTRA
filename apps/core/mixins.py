"""
Миксины для tenant-safe сериализаторов и моделей.
"""
from django.core.exceptions import ValidationError


class TenantFilteredSerializerMixin:
    """
    Автоматическая фильтрация FK-полей по tenant текущего пользователя.

    Использование:
        class TransferRecordSerializer(TenantFilteredSerializerMixin, ModelSerializer):
            tenant_filtered_fields = {"animal": Animal, "to_group": HousingGroup}
    """

    tenant_filtered_fields = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request and hasattr(request, "user") and hasattr(request.user, "tenant"):
            tenant = request.user.tenant
            if tenant:
                for field_name, model_ref in self.tenant_filtered_fields.items():
                    if field_name in self.fields:
                        model_class = self._resolve_model(model_ref)
                        self.fields[field_name].queryset = model_class.objects.filter(tenant=tenant)

    @staticmethod
    def _resolve_model(model_ref):
        """Resolve model class from string 'app_label.ModelName' or direct class."""
        if isinstance(model_ref, str):
            from django.apps import apps
            return apps.get_model(model_ref)
        return model_ref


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
        for field_name in self.tenant_fk_fields:
            fk_id = getattr(self, f"{field_name}_id", None)
            if fk_id is None:
                continue
            fk_obj = getattr(self, field_name, None)
            if fk_obj is None:
                continue
            fk_tenant = getattr(fk_obj, "tenant_id", None)
            if fk_tenant is not None and fk_tenant != self.tenant_id:
                raise ValidationError(
                    {field_name: f"Объект «{field_name}» принадлежит другому хозяйству."}
                )
