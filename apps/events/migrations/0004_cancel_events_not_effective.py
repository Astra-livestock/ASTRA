"""События-отмены становятся «недействующими» (.full-review Q-H1)."""
from django.db import migrations


def forwards(apps, schema_editor):
    for name in ("WeighingRecord", "TransferRecord", "CullingDecision"):
        model = apps.get_model("events", name)
        model.objects.filter(cancels__isnull=False, is_effective=True).update(is_effective=False)


class Migration(migrations.Migration):
    dependencies = [("events", "0003_alter_historicalcullingdecision_history_type_and_more")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
