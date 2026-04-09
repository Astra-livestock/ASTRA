from django import forms

from .models import CullingDecision, TransferRecord, WeighingRecord


class WeighingForm(forms.ModelForm):
    class Meta:
        model = WeighingRecord
        fields = ("animal", "event_date", "weight", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }


class TransferForm(forms.ModelForm):
    class Meta:
        model = TransferRecord
        fields = ("animal", "event_date", "to_group", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }


class CullingForm(forms.ModelForm):
    class Meta:
        model = CullingDecision
        fields = ("animal", "event_date", "reason", "details", "comment")
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
        }
