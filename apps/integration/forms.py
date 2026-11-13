"""Формы раздела «Синхронизация» (.full-review F-M6)."""
from django import forms
from django.utils.translation import gettext_lazy

from .models import ReconciliationConflict


class ConflictResolutionForm(forms.Form):
    resolution = forms.ChoiceField(choices=[("local", gettext_lazy("локальная версия")), ("remote", gettext_lazy("удалённая версия")),
                                            ("manual", gettext_lazy("ручное решение"))])


class ManualOutboxResolutionForm(forms.Form):
    note = forms.CharField(max_length=500, required=False)


class ReconciliationDecisionForm(forms.Form):
    status = forms.ChoiceField(choices=[
        c for c in ReconciliationConflict.Status.choices if c[0] != ReconciliationConflict.Status.OPEN
    ])
    note = forms.CharField(max_length=1000, required=False)
