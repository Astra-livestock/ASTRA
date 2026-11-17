from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0006_tenant_country_profile'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='language',
            field=models.CharField(blank=True, choices=[('ru', 'Русский'), ('en', 'English')], help_text='Запоминается при переключении языка; на нём приходят письма.', max_length=8, verbose_name='Язык интерфейса'),
        ),
    ]
