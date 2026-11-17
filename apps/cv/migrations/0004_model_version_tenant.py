"""Хозяйство у версии модели: дообученные модели видны только своему хозяйству.

Уже созданные дообученные модели получают хозяйство задачи обучения, которая
их выпустила; остальные остаются общими (tenant пуст).
"""

import django.db.models.deletion
from django.db import migrations, models


def assign_fine_tuned(apps, schema_editor):
    LabTrainingJob = apps.get_model("cv_lab", "LabTrainingJob")
    ModelVersion = apps.get_model("cv", "ModelVersion")
    jobs = LabTrainingJob.objects.filter(output_model_version__isnull=False).values_list(
        "output_model_version_id", "lab_session__tenant_id",
    )
    for mv_id, tenant_id in jobs:
        ModelVersion.objects.filter(pk=mv_id, tenant__isnull=True).update(tenant_id=tenant_id)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0008_ui_labels'),
        ('cv', '0003_ui_labels'),
        ('cv_lab', '0002_ui_labels'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelversion',
            name='tenant',
            field=models.ForeignKey(blank=True, help_text='Пусто — общая модель для всех хозяйств; иначе модель, дообученная на данных хозяйства.', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='model_versions', to='accounts.tenant', verbose_name='Хозяйство'),
        ),
        migrations.RunPython(assign_fine_tuned, migrations.RunPython.noop),
    ]
