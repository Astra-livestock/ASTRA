"""
Ядро, последние ветки: числа из Excel в импорте, существующая порода,
миграция «один основной идентификатор», сериализатор без запроса,
ошибки clean() модели через API, загрузка вложения и правила уведомлений.
"""
import importlib
import uuid
from datetime import date
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core import importers
from apps.core.models import Attachment, Breed
from apps.core.serializers import AttachmentSerializer
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.feed.models import FeedBatch, FeedItem, FeedWarehouse
from apps.notifications.models import NotificationRule


def test_excel_numbers_become_text():
    assert importers._text(1001.0) == "1001" and importers._text(2.5) == "2.5"


@pytest.mark.django_db
def test_existing_breed_found_case_insensitive():
    breed = Breed.objects.create(species=SpeciesFactory(), name="Романовская")
    assert importers._get_or_create_breed(breed.species, "романовская") == breed


def test_primary_identifier_migration_keeps_newest():
    migration = importlib.import_module("apps.core.migrations.0008_one_primary_identifier")
    animal = uuid.uuid4()
    newest, older = SimpleNamespace(pk=1, animal_id=animal), SimpleNamespace(pk=2, animal_id=animal)
    model = mock.Mock()
    model.objects.filter.return_value.order_by.return_value = [newest, older]
    migration.keep_one_primary(SimpleNamespace(get_model=lambda app, name: model), None)
    model.objects.filter.assert_called_with(pk=2)
    model.objects.filter.return_value.update.assert_called_once_with(is_primary=False)


def test_serializer_without_request_keeps_querysets():
    serializer = AttachmentSerializer()
    assert serializer.fields["animal"].queryset.model.__name__ == "Animal"


@pytest.mark.django_db
class TestApi:
    @pytest.fixture
    def api(self):
        user = UserFactory(role="admin")
        api = APIClient()
        api.force_authenticate(user)
        api.user = user
        return api

    def test_model_clean_errors_become_400(self, api):
        tenant = api.user.tenant
        item = FeedItem.objects.create(sku="A", name="Овёс", feed_type=FeedItem.FeedType.GRAIN,
                                       unit=FeedItem.Unit.KG, tenant=tenant)
        batch = FeedBatch.objects.create(feed_item=item, batch_number="1", tenant=tenant)
        warehouse = FeedWarehouse.objects.create(name="Склад", tenant=tenant)
        base = {"movement_type": "transfer_out", "batch": str(batch.pk), "warehouse": str(warehouse.pk),
                "quantity": "1", "unit": "kg", "movement_date": date.today().isoformat()}
        no_destination = api.post("/api/feed-movements/", {**base, "idempotency_key": str(uuid.uuid4())},
                                  format="json")
        assert no_destination.status_code == 400 and "destination_warehouse" in no_destination.json()
        same = api.post("/api/feed-movements/", {**base, "idempotency_key": str(uuid.uuid4()),
                                                 "destination_warehouse": str(warehouse.pk)}, format="json")
        assert same.status_code == 400 and "отличаться" in str(same.json())

    def test_attachment_upload(self, api, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        animal = AnimalFactory(tenant=api.user.tenant)
        pdf = SimpleUploadedFile("vet.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf")
        resp = api.post("/api/attachments/", {"animal": str(animal.pk), "file": pdf}, format="multipart")
        assert resp.status_code == 201, resp.content
        assert Attachment.objects.get(pk=resp.json()["id"]).uploaded_by == api.user

    def test_notification_rules_of_own_farm(self, api):
        NotificationRule.objects.create(tenant=api.user.tenant, event_type="system", channel="email")
        assert api.get("/api/notification-rules/").json()["count"] == 1


@pytest.mark.django_db
def test_weighing_form_preselects_animal(client):
    animal = AnimalFactory()
    client.force_login(UserFactory(role="admin", tenant=animal.tenant))
    resp = client.get("/weighings/create/", {"animal": str(animal.pk)})
    assert resp.context["selected_animal_obj"] == animal
