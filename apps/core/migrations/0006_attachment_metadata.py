"""
Adds Attachment.content_type, Attachment.size_bytes,
plus FileExtensionValidator + size validator on Attachment.file (no DB change for validators).
"""
import django.core.validators
from django.db import migrations, models

import apps.core.validators


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0005_migrate_rfid_to_identifier"),
    ]

    operations = [
        migrations.AddField(
            model_name="attachment",
            name="content_type",
            field=models.CharField(
                blank=True,
                help_text="Заполняется автоматически при загрузке.",
                max_length=100,
                verbose_name="MIME-тип",
            ),
        ),
        migrations.AddField(
            model_name="attachment",
            name="size_bytes",
            field=models.PositiveBigIntegerField(
                blank=True,
                null=True,
                verbose_name="Размер (байт)",
            ),
        ),
        migrations.AlterField(
            model_name="attachment",
            name="file",
            field=models.FileField(
                upload_to="attachments/%Y/%m/",
                validators=[
                    django.core.validators.FileExtensionValidator(
                        allowed_extensions=[
                            "jpg", "jpeg", "png", "webp", "gif", "heic", "heif",
                            "pdf",
                            "doc", "docx", "xls", "xlsx", "ods", "odt",
                            "txt", "csv",
                        ],
                    ),
                    apps.core.validators.validate_attachment_size,
                ],
                verbose_name="Файл",
            ),
        ),
    ]
