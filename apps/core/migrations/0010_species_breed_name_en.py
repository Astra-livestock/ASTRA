from django.db import migrations, models

# Копия apps.core.reference_names на момент миграции (миграция не должна
# зависеть от кода, который может измениться).
SPECIES_EN = {
    "sheep": "Sheep and goats", "goat": "Goats", "cattle_dairy": "Dairy cattle",
    "cattle_beef": "Beef cattle", "horse": "Horses", "pig": "Pigs",
}
BREEDS_EN = {
    "Романовская": "Romanov", "Эдильбаевская": "Edilbaev", "Меринос": "Merino",
    "Голштинская": "Holstein", "Симментальская": "Simmental", "Айрширская": "Ayrshire",
    "Абердин-ангусская": "Aberdeen Angus", "Герефордская": "Hereford",
}


def fill_english_names(apps, schema_editor):
    Species = apps.get_model("core", "Species")
    Breed = apps.get_model("core", "Breed")
    for code, name_en in SPECIES_EN.items():
        Species.objects.filter(code=code, name_en="").update(name_en=name_en)
    for name, name_en in BREEDS_EN.items():
        Breed.objects.filter(name=name, name_en="").update(name_en=name_en)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0009_animal_search_trigram'),
    ]

    operations = [
        migrations.AddField(
            model_name='breed',
            name='name_en',
            field=models.CharField(blank=True, max_length=200, verbose_name='Название (англ.)'),
        ),
        migrations.AddField(
            model_name='species',
            name='name_en',
            field=models.CharField(blank=True, max_length=100, verbose_name='Название (англ.)'),
        ),
        migrations.RunPython(fill_english_names, migrations.RunPython.noop),
    ]
