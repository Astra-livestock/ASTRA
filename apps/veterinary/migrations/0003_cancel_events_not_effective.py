"""События-отмены становятся «недействующими» (.full-review Q-H1)."""
from django.db import migrations


def forwards(apps, schema_editor):
    model = apps.get_model("veterinary", "VeterinaryAction")
    model.objects.filter(cancels__isnull=False, is_effective=True).update(is_effective=False)


class Migration(migrations.Migration):
    dependencies = [("veterinary", "0002_alter_historicalveterinaryaction_history_type")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
