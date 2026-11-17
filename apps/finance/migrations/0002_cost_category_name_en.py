from django.db import migrations, models

DEFAULT_NAMES_EN = {
    "FEED": "Feed", "LABOR": "Labour", "VET": "Veterinary", "UTIL": "Electricity and utilities",
    "FUEL": "Fuel", "DEPR": "Depreciation", "DEATH": "Deaths and losses", "OTHER": "Other",
}


def fill_english_names(apps, schema_editor):
    CostCategory = apps.get_model("finance", "CostCategory")
    for code, name_en in DEFAULT_NAMES_EN.items():
        CostCategory.objects.filter(code=code, name_en="").update(name_en=name_en)


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='costcategory',
            name='name_en',
            field=models.CharField(blank=True, max_length=200, verbose_name='Название (англ.)'),
        ),
        migrations.RunPython(fill_english_names, migrations.RunPython.noop),
    ]
