from django import forms

from .models import Animal, Breed, HousingGroup, Location


class AnimalForm(forms.ModelForm):
    class Meta:
        model = Animal
        fields = (
            "inventory_number", "name", "species", "breed", "sex",
            "date_of_birth", "current_group", "status", "rfid_tag", "photo",
        )
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
        }


class HousingGroupForm(forms.ModelForm):
    class Meta:
        model = HousingGroup
        fields = ("name", "location", "species", "capacity")


class BreedForm(forms.ModelForm):
    class Meta:
        model = Breed
        fields = ("species", "name")


class LocationForm(forms.ModelForm):
    class Meta:
        model = Location
        fields = ("name", "type", "parent")
