from django import forms
from django.utils.translation import gettext, gettext_lazy

from .models import Animal, Breed, HousingGroup, Location


class TenantScopedFormMixin:
    """
    Ограничивает queryset'ы FK-полей формы хозяйством текущего пользователя.

    Web-аналог TenantFilteredSerializerMixin для DRF: без него в POST можно
    подставить UUID животного/группы/препарата чужого хозяйства — ModelForm
    по умолчанию валидирует FK по всей таблице, а BaseEvent.save() не вызывает
    full_clean(), так что cross-FK проверка модели не срабатывает.

    Использование:
        class WeighingForm(TenantScopedFormMixin, forms.ModelForm):
            tenant_scoped_fields = ("animal",)

        form = WeighingForm(request.POST, tenant=request.user.tenant)
    """

    tenant_scoped_fields: tuple[str, ...] = ()

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        for name in self.tenant_scoped_fields:
            field = self.fields.get(name)
            if field is None:
                continue
            model = field.queryset.model
            field.queryset = model.objects.filter(tenant=tenant) if tenant else model.objects.none()


class AnimalForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("current_group",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.tenant:
            from apps.licensing.services import species_queryset_for

            # только виды включённых модулей хозяйства (A-16)
            self.fields["species"].queryset = species_queryset_for(self.tenant)

    class Meta:
        model = Animal
        fields = (
            "inventory_number", "name", "species", "breed", "sex",
            "date_of_birth", "current_group", "status", "rfid_tag", "photo",
        )
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
        }

    # UniqueConstraint'ы (tenant, inventory_number) и (tenant, rfid_tag) не
    # проверяются ModelForm.validate_unique(), т.к. tenant не поле формы —
    # проверяем явно, иначе дубликат превращается в IntegrityError (HTTP 500).
    def _others_in_tenant(self):
        qs = Animal.objects.filter(tenant=self.tenant)
        if self.instance.pk and not self.instance._state.adding:
            qs = qs.exclude(pk=self.instance.pk)
        return qs

    def clean_inventory_number(self):
        value = self.cleaned_data["inventory_number"]
        if self.tenant and self._others_in_tenant().filter(inventory_number=value).exists():
            raise forms.ValidationError(gettext("Животное с таким инвентарным номером уже есть в хозяйстве."))
        return value

    def clean_rfid_tag(self):
        value = self.cleaned_data.get("rfid_tag", "")
        if value and self.tenant and self._others_in_tenant().filter(rfid_tag=value).exists():
            raise forms.ValidationError(gettext("Животное с такой RFID-меткой уже есть в хозяйстве."))
        return value


class HousingGroupForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("location",)

    class Meta:
        model = HousingGroup
        fields = ("name", "location", "species", "capacity")


class BreedForm(forms.ModelForm):
    class Meta:
        model = Breed
        fields = ("species", "name")


class LocationForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("parent",)

    class Meta:
        model = Location
        fields = ("name", "type", "parent")


class AnimalIdentifierForm(forms.ModelForm):
    """Добавление идентификатора с карточки животного (F-M6): дата и обязательные
    поля проверяются формой, правило «один основной» — в AnimalIdentifier.save()."""

    applied_at = forms.DateField(label=gettext_lazy("Дата установки"), required=False)

    class Meta:
        from .models import AnimalIdentifier

        model = AnimalIdentifier
        fields = ["identifier_type", "value", "location_on_body", "is_primary", "applied_at"]

    def clean_value(self):
        return self.cleaned_data["value"].strip()


class AttachmentForm(forms.ModelForm):
    class Meta:
        from .models import Attachment

        model = Attachment
        fields = ["file", "description"]
