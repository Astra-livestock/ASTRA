"""Поиск по животным (icontains → UPPER(col) LIKE) по триграммным GIN-индексам (P-L7)."""
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations
from django.db.models.functions import Upper


class Migration(migrations.Migration):
    dependencies = [("core", "0008_one_primary_identifier")]

    operations = [
        TrigramExtension(),
        migrations.AddIndex(
            model_name="animal",
            index=GinIndex(OpClass(Upper("inventory_number"), name="gin_trgm_ops"), name="animal_inv_trgm"),
        ),
        migrations.AddIndex(
            model_name="animal",
            index=GinIndex(OpClass(Upper("name"), name="gin_trgm_ops"), name="animal_name_trgm"),
        ),
        migrations.AddIndex(
            model_name="animal",
            index=GinIndex(OpClass(Upper("rfid_tag"), name="gin_trgm_ops"), name="animal_rfid_trgm"),
        ),
    ]
