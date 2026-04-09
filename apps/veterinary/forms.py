from django import forms

from .models import VetDrug, VeterinaryAction, VetSchedule


class VeterinaryActionForm(forms.ModelForm):
    class Meta:
        model = VeterinaryAction
        fields = [
            "animal", "event_date", "action_type", "drug", "dose",
            "diagnosis", "result", "body_temperature",
            "next_scheduled_date", "comment",
        ]
        widgets = {
            "event_date": forms.DateInput(attrs={"type": "date"}),
            "next_scheduled_date": forms.DateInput(attrs={"type": "date"}),
            "diagnosis": forms.Textarea(attrs={"rows": 3}),
            "result": forms.Textarea(attrs={"rows": 3}),
            "comment": forms.Textarea(attrs={"rows": 2}),
        }


class VetDrugForm(forms.ModelForm):
    class Meta:
        model = VetDrug
        fields = [
            "name", "active_ingredient", "manufacturer",
            "withdrawal_period_meat_days", "withdrawal_period_milk_days",
            "storage_conditions",
        ]


class VetScheduleForm(forms.ModelForm):
    class Meta:
        model = VetSchedule
        fields = [
            "animal", "housing_group", "action_type", "drug",
            "scheduled_date", "note",
        ]
        widgets = {
            "scheduled_date": forms.DateInput(attrs={"type": "date"}),
            "note": forms.Textarea(attrs={"rows": 2}),
        }
