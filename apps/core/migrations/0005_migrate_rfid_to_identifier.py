"""
Data migration: переносит непустые Animal.rfid_tag в AnimalIdentifier(type='rfid').
"""
from django.db import migrations


def forward(apps, schema_editor):
    Animal = apps.get_model("core", "Animal")
    AnimalIdentifier = apps.get_model("core", "AnimalIdentifier")

    animals_with_rfid = Animal.objects.exclude(rfid_tag="").exclude(rfid_tag__isnull=True)
    identifiers = []
    for animal in animals_with_rfid.iterator(chunk_size=500):
        identifiers.append(
            AnimalIdentifier(
                animal=animal,
                identifier_type="rfid",
                value=animal.rfid_tag,
                is_primary=True,
                is_active=True,
                applied_at=animal.date_of_birth,
                tenant_id=animal.tenant_id,
            )
        )
    if identifiers:
        AnimalIdentifier.objects.bulk_create(identifiers, ignore_conflicts=True)


def backward(apps, schema_editor):
    AnimalIdentifier = apps.get_model("core", "AnimalIdentifier")
    AnimalIdentifier.objects.filter(identifier_type="rfid").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_add_animal_identifier"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
