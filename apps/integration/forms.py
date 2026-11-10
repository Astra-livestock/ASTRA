"""Формы раздела «Синхронизация» (.full-review F-M6)."""
from django import forms

from .models import ReconciliationConflict


class ConflictResolutionForm(forms.Form):
    resolution = forms.ChoiceField(choices=[("local", "локальная версия"), ("remote", "удалённая версия"),
                                            ("manual", "ручное решение")])


class ManualOutboxResolutionForm(forms.Form):
    note = forms.CharField(max_length=500, required=False)


class ReconciliationDecisionForm(forms.Form):
    status = forms.ChoiceField(choices=[
        c for c in ReconciliationConflict.Status.choices if c[0] != ReconciliationConflict.Status.OPEN
    ])
    note = forms.CharField(max_length=1000, required=False)
