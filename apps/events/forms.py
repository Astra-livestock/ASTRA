from django import forms

from apps.core.forms import TenantScopedFormMixin

from .models import CullingDecision, TransferRecord, WeighingRecord


class WeighingForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("animal",)

    class Meta:
        model = WeighingRecord
        fields = ("animal", "event_date", "weight", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }


class TransferForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("animal", "to_group")

    class Meta:
        model = TransferRecord
        fields = ("animal", "event_date", "to_group", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }


class CullingForm(TenantScopedFormMixin, forms.ModelForm):
    tenant_scoped_fields = ("animal",)

    class Meta:
        model = CullingDecision
        fields = ("animal", "event_date", "reason", "details", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }
