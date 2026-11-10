# Один основной идентификатор на животное (.full-review M-7).
# Сначала приводим данные: если у животного несколько основных, основным
# остаётся самый свежий (по дате установки), затем создаём ограничение.

from django.db import migrations, models


def keep_one_primary(apps, schema_editor):
    AnimalIdentifier = apps.get_model("core", "AnimalIdentifier")
    seen = set()
    for ident in AnimalIdentifier.objects.filter(is_primary=True).order_by("animal_id", "-applied_at", "-created_at"):
        if ident.animal_id in seen:
            AnimalIdentifier.objects.filter(pk=ident.pk).update(is_primary=False)
        else:
            seen.add(ident.animal_id)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_add_animal_identifier'),
        ('core', '0007_attachment_signature_validator'),
    ]

    operations = [
        migrations.RunPython(keep_one_primary, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='animalidentifier',
            constraint=models.UniqueConstraint(condition=models.Q(('is_primary', True)), fields=('animal',), name='one_primary_identifier_per_animal'),
        ),
    ]
