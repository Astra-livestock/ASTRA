"""
Регрессионные тесты на баги, найденные при эксплуатации проекта.

Каждый тест воспроизводит конкретный дефект, который раньше приводил
к HTTP 500, тихой потере данных или нарушению изоляции хозяйств.
"""
import io
from datetime import date

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import Client, override_settings
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Animal
from apps.core.tests.factories import (
    AnimalFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)


def _web_client(user):
    client = Client()
    client.force_login(user)
    return client


# ---------------------------------------------------------------------------
# Web UI
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAnimalFormPages:
    def test_animal_create_page_renders(self):
        """GET /animals/create/ падал с 500: шаблон вызывал str() у пустого Animal."""
        user = UserFactory(role="zootech")
        resp = _web_client(user).get("/animals/create/")
        assert resp.status_code == 200
        assert "Новое животное" in resp.content.decode()

    def test_animal_edit_page_renders(self):
        user = UserFactory(role="admin")
        animal = AnimalFactory(tenant=user.tenant)
        resp = _web_client(user).get(f"/animals/{animal.id}/edit/")
        assert resp.status_code == 200
        assert "Редактировать" in resp.content.decode()

    def test_duplicate_inventory_number_is_form_error_not_500(self):
        user = UserFactory(role="admin")
        existing = AnimalFactory(tenant=user.tenant)
        resp = _web_client(user).post("/animals/create/", {
            "inventory_number": existing.inventory_number,
            "species": str(existing.species_id),
            "breed": str(existing.breed_id),
            "sex": "female",
            "date_of_birth": "2024-01-01",
            "status": "active",
        })
        assert resp.status_code == 200
        assert "уже есть в хозяйстве" in resp.content.decode()
        assert Animal.objects.filter(tenant=user.tenant).count() == 1


@pytest.mark.django_db
class TestWebFormsTenantScoping:
    """Web-формы не должны принимать FK на объекты чужого хозяйства."""

    def setup_method(self):
        self.species = SpeciesFactory()
        self.user = UserFactory(role="admin")
        self.foreign_tenant = TenantFactory()
        self.foreign_animal = AnimalFactory(tenant=self.foreign_tenant, species=self.species)
        self.client = _web_client(self.user)

    def test_weighing_for_foreign_animal_rejected(self):
        from apps.events.models import WeighingRecord

        resp = self.client.post("/weighings/create/", {
            "animal": str(self.foreign_animal.id),
            "event_date": "2026-01-10",
            "weight": "50.0",
        })
        assert resp.status_code == 200  # форма с ошибкой, без редиректа
        assert not WeighingRecord.objects.filter(animal=self.foreign_animal).exists()

    def test_transfer_to_foreign_group_rejected(self):
        from apps.events.models import TransferRecord

        own_animal = AnimalFactory(tenant=self.user.tenant, species=self.species)
        foreign_group = HousingGroupFactory(
            location=LocationFactory(tenant=self.foreign_tenant), species=self.species,
        )
        resp = self.client.post("/transfers/create/", {
            "animal": str(own_animal.id),
            "event_date": "2026-01-10",
            "to_group": str(foreign_group.id),
        })
        assert resp.status_code == 200
        assert not TransferRecord.objects.filter(animal=own_animal).exists()

    def test_vet_action_for_foreign_animal_rejected(self):
        from apps.veterinary.models import VeterinaryAction

        resp = self.client.post("/vet/create/", {
            "animal": str(self.foreign_animal.id),
            "event_date": "2026-01-10",
            "action_type": "inspection",
        })
        assert resp.status_code == 200
        assert not VeterinaryAction.objects.filter(animal=self.foreign_animal).exists()

    def test_duplicate_drug_name_is_form_error_not_500(self):
        from apps.veterinary.models import VetDrug

        VetDrug.objects.create(name="Ивермек", tenant=self.user.tenant)
        resp = self.client.post("/vet/drugs/create/", {
            "name": "Ивермек",
            "withdrawal_period_meat_days": 0,
            "withdrawal_period_milk_days": 0,
        })
        assert resp.status_code == 200
        assert VetDrug.objects.filter(tenant=self.user.tenant, name="Ивермек").count() == 1


# ---------------------------------------------------------------------------
# Импорт Excel через общий storage (а не /tmp web-контейнера)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestExcelImport:
    def _xlsx_bytes(self, rows):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["inv", "name", "species", "breed", "sex", "dob", "rfid"])
        for row in rows:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_import_task_reads_from_default_storage(self, settings, tmp_path):

        from apps.core.tasks import import_animals_task

        settings.MEDIA_ROOT = str(tmp_path)
        SpeciesFactory(code="sheep")
        user = UserFactory(role="zootech")
        path = default_storage.save("imports/test.xlsx", ContentFile(self._xlsx_bytes([
            ["A-1", "Белка", "sheep", "Романовская", "female", "2024-03-01", "RF-1"],
            # дубликат RFID — раньше IntegrityError обрушивал весь импорт
            ["A-2", "Стрелка", "sheep", "Романовская", "female", "2024-03-02", "RF-1"],
            ["A-3", "", "unicorn", "X", "male", "2024-03-03", ""],
        ])))

        import_animals_task(path, str(user.id), str(user.tenant_id), "import_test_key")

        from apps.core import async_status

        result = async_status.get_status("import_test_key")
        assert result["done"] is True
        assert "Импортировано: 1" in result["message"]
        assert len(result["errors"]) == 2
        assert Animal.objects.filter(tenant=user.tenant, inventory_number="A-1").exists()
        assert not default_storage.exists(path), "загруженный файл должен удаляться"

    def test_import_view_saves_upload_to_storage(self, settings, tmp_path):
        from django.core.files.uploadedfile import SimpleUploadedFile

        settings.MEDIA_ROOT = str(tmp_path)
        SpeciesFactory(code="sheep")
        user = UserFactory(role="admin")
        upload = SimpleUploadedFile("animals.xlsx", self._xlsx_bytes([
            ["B-1", "Ромашка", "sheep", "Романовская", "female", "2024-03-01", ""],
        ]))
        resp = _web_client(user).post("/import/", {"file": upload})
        assert resp.status_code == 200
        # CELERY_TASK_ALWAYS_EAGER в тестах → задача уже выполнена
        assert Animal.objects.filter(tenant=user.tenant, inventory_number="B-1").exists()

    def test_import_view_rejects_non_excel(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        user = UserFactory(role="admin")
        upload = SimpleUploadedFile("evil.sh", b"#!/bin/sh")
        resp = _web_client(user).post("/import/", {"file": upload})
        assert resp.status_code == 200
        assert "только файлы Excel" in resp.content.decode()


# ---------------------------------------------------------------------------
# Celery beat ↔ зарегистрированные задачи
# ---------------------------------------------------------------------------


def test_every_beat_task_is_registered():
    """daily_backup регистрировался под другим именем → beat слал unregistered task."""
    from django.conf import settings

    from config.celery import app

    app.loader.import_default_modules()
    for entry in settings.CELERY_BEAT_SCHEDULE.values():
        assert entry["task"] in app.tasks, f"{entry['task']} не зарегистрирована в Celery"


# ---------------------------------------------------------------------------
# Одобрение заявки → письмо пользователю
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_approve_user_sends_notification_and_email(django_capture_on_commit_callbacks):
    """send_email_task вызывался с несуществующими kwargs → письмо не уходило.
    Письмо ставится в очередь после коммита транзакции."""
    from apps.accounts.models import User
    from apps.notifications.models import Notification

    admin = UserFactory(role="admin")
    pending = User.objects.create_user(
        email="new@farm.local", password="x" * 12, tenant=admin.tenant,
        is_active=False, first_name="Иван",
    )
    with django_capture_on_commit_callbacks(execute=True):
        resp = _web_client(admin).post(f"/accounts/pending-users/{pending.id}/approve/", {"role": "vet"})
    assert resp.status_code == 302

    pending.refresh_from_db()
    assert pending.is_active and pending.role == "vet"
    note = Notification.objects.get(user=pending)
    assert note.email_sent is True
    assert any("new@farm.local" in m.to for m in mail.outbox)


# ---------------------------------------------------------------------------
# API: эскалация ролей
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestUserRoleEscalation:
    def setup_method(self):
        self.admin = UserFactory(role="admin")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_cannot_create_temp_admin_via_api(self):
        resp = self.client.post("/api/users/", {
            "email": "x@farm.local", "password": "p" * 12, "role": "temp_admin",
        })
        assert resp.status_code == 400

    def test_cannot_move_user_to_foreign_tenant(self):
        other = UserFactory(role="viewer", tenant=self.admin.tenant)
        foreign = TenantFactory()
        resp = self.client.patch(f"/api/users/{other.id}/", {"tenant": str(foreign.id)}, format="json")
        assert resp.status_code == 200
        other.refresh_from_db()
        assert other.tenant_id == self.admin.tenant_id

    def test_web_admin_cannot_create_support_role(self):
        from apps.accounts.models import User

        resp = _web_client(self.admin).post("/admin-panel/users/create/", {
            "email": "s@farm.local", "password": "p" * 12, "role": "support",
        })
        assert resp.status_code == 302
        assert not User.objects.filter(email="s@farm.local").exists()


# ---------------------------------------------------------------------------
# EffectiveState: отмена единственного перемещения
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_cancel_only_transfer_returns_animal_to_original_group():
    from apps.core.services import EffectiveStateService, mark_cancelled
    from apps.events.models import TransferRecord

    user = UserFactory(role="admin")
    species = SpeciesFactory()
    loc = LocationFactory(tenant=user.tenant)
    group_a = HousingGroupFactory(location=loc, species=species)
    group_b = HousingGroupFactory(location=loc, species=species)
    animal = AnimalFactory(tenant=user.tenant, species=species, current_group=group_a)

    transfer = TransferRecord.objects.create(
        animal=animal, event_date=date(2026, 1, 1), from_group=group_a,
        to_group=group_b, tenant=user.tenant, recorded_by=user,
    )
    EffectiveStateService.recalculate_animal(animal)
    assert animal.current_group == group_b

    cancel = TransferRecord.objects.create(
        animal=animal, event_date=date(2026, 1, 1), from_group=group_a,
        to_group=group_b, cancels=transfer, tenant=user.tenant, recorded_by=user,
    )
    mark_cancelled(transfer, cancel)
    EffectiveStateService.recalculate_animal(animal)
    animal.refresh_from_db()
    assert animal.current_group == group_a


@pytest.mark.django_db
def test_correcting_already_corrected_event_rejected():
    from apps.events.models import WeighingRecord

    user = UserFactory(role="admin")
    animal = AnimalFactory(tenant=user.tenant)
    client = APIClient()
    client.force_authenticate(user)
    resp = client.post("/api/weighings/", {
        "animal": str(animal.id), "event_date": "2026-01-01", "weight": "40.0",
    })
    assert resp.status_code == 201
    original_id = resp.json()["id"]
    assert client.post(f"/api/weighings/{original_id}/correct/", {"weight": "41.0"}).status_code == 201
    # оригинал уже заменён — повторная коррекция не должна ветвить цепочку
    resp = client.post(f"/api/weighings/{original_id}/correct/?all=true", {"weight": "42.0"})
    assert resp.status_code == 400
    assert WeighingRecord.objects.filter(animal=animal).count() == 2


# ---------------------------------------------------------------------------
# ВетИС: payload маппера ↔ builder операции
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestVetisPayloadContract:
    def test_weighing_payload_builds_body(self):
        """builder искал ключ 'weight', а маппер кладёт 'weight_kg' → всё в DEAD_LETTER."""
        from apps.events.models import WeighingRecord
        from apps.integration.mappers import map_weighing_to_herriot
        from apps.integration.operations import get_operation

        user = UserFactory(role="admin")
        animal = AnimalFactory(tenant=user.tenant)
        w = WeighingRecord.objects.create(
            animal=animal, event_date=date(2026, 1, 1), weight="45.50",
            tenant=user.tenant, recorded_by=user,
        )
        payload = map_weighing_to_herriot(w).model_dump(mode="json")
        xml = get_operation("weighing.created").build_body(payload)
        assert "<hrt:weight>45.50</hrt:weight>" in xml

    def test_vet_action_dose_reaches_body(self):
        from apps.integration.operations import get_operation

        xml = get_operation("vet_action.created").build_body({
            "event_id": "e1", "animal_id": "a1", "animal_inv": "INV",
            "action_type": "treatment", "dose": "2 мл", "drug_id": None,
            "event_date": "2026-01-01",
        })
        assert "<hrt:dosage>2 мл</hrt:dosage>" in xml

    def test_signal_links_outbox_to_entity(self):
        from apps.integration.models import OutboxEvent

        user = UserFactory(role="admin")
        animal = AnimalFactory(tenant=user.tenant)
        event = OutboxEvent.objects.get(event_type="animal.created", entity_id=animal.id)
        assert event.entity_type == "animal"

    def test_breed_name_and_species_subtype_resolve_after_dictionary_refresh(self):
        """После refresh справочников animal.created с породой-названием и
        видом cattle_dairy уходил в DEAD_LETTER (ValueError в builder)."""
        from apps.integration.dictionaries import MockDictionaryServiceClient, refresh_all_dictionaries
        from apps.integration.operations import get_operation

        refresh_all_dictionaries(client=MockDictionaryServiceClient())
        xml = get_operation("animal.created").build_body({
            "animal_id": "a1", "inventory_number": "INV-1",
            "species_code": "cattle_dairy", "breed_code": "Голштинская",
            "sex": "female", "date_of_birth": "2024-01-01",
        })
        assert "<hrt:species>sp-cattle-guid</hrt:species>" in xml
        assert "<hrt:breed>br-hol-guid</hrt:breed>" in xml

        # незнакомая порода (необязательное поле) не роняет событие
        xml = get_operation("animal.created").build_body({
            "animal_id": "a2", "inventory_number": "INV-2",
            "species_code": "sheep", "breed_code": "Эдильбаевская",
            "sex": "male", "date_of_birth": "2024-01-01",
        })
        assert "<hrt:species>sp-sheep-guid</hrt:species>" in xml


@pytest.mark.django_db(transaction=True)
def test_reconciliation_apply_change_outside_atomic():
    """select_for_update() вне транзакции → TransactionManagementError в Celery."""
    from apps.integration.models import ReconciliationConflict, VetisEntityRef
    from apps.integration.reconciliation import pull_changes
    from apps.integration.transport.base import ChangeRecord
    from apps.integration.transport.mock_client import MockVetisClient

    MockVetisClient.reset()
    tenant = TenantFactory()
    VetisEntityRef.objects.create(
        local_entity_type="animal", local_entity_id="00000000-0000-0000-0000-000000000001",
        entity_guid="guid-1", record_uuid="uuid-old", tenant=tenant,
    )
    MockVetisClient.inject_change("animal", ChangeRecord(
        entity_guid="guid-1", record_uuid="uuid-new", change_type="UPDATED",
        modified_at="2026-01-01T00:00:00Z", payload={},
    ))
    try:
        summary = pull_changes(tenant, "animal", client=MockVetisClient())
    finally:
        MockVetisClient.reset()
    assert summary.conflicts == 1
    assert ReconciliationConflict.objects.filter(entity_guid="guid-1").exists()


@pytest.mark.django_db
def test_analytics_months_param_garbage_is_not_500():
    user = UserFactory(role="viewer")
    client = APIClient()
    client.force_authenticate(user)
    assert client.get("/api/analytics/weights/?months=abc").status_code == 200
    assert client.get("/api/analytics/events/?months=").status_code == 200



def test_tasks_routed_to_queue_consumed_by_worker():
    """docker-compose worker слушает только `-Q default` — задачи должны идти туда."""
    import re
    from pathlib import Path

    from django.conf import settings

    from config.celery import app

    compose = (Path(settings.BASE_DIR) / "docker-compose.yml").read_text(encoding="utf-8")
    worker_queues = set(re.search(r"celery -A config worker[^\n]*-Q (\S+)", compose).group(1).split(","))
    assert app.conf.task_default_queue in worker_queues


# ---------------------------------------------------------------------------
# Стабильность (11.2026, второй проход)
# ---------------------------------------------------------------------------


def test_mock_vetis_poll_works_from_another_process(monkeypatch):
    """Mock ВетИС хранил заявки только в памяти: poll из другого процесса
    Celery (prefork -c 2) получал REJECTED «not found»."""
    from apps.integration.transport.mock_client import MockVetisClient

    MockVetisClient.reset()
    monkeypatch.setattr(MockVetisClient, "HAPPY_DELAY_SEC", 0.0)
    try:
        result = MockVetisClient().submit(
            operation_code="RegisterAnimal", body_xml="<a/>", local_transaction_id="ltx-xproc",
        )
        # «Другой процесс»: память пуста, остаётся только общий cache
        MockVetisClient._store.clear()
        poll = MockVetisClient().poll(result.application_id)
        assert poll.state == "COMPLETED"

        # Дедупликация по localTransactionId тоже работает через cache
        MockVetisClient._store.clear()
        again = MockVetisClient().submit(
            operation_code="RegisterAnimal", body_xml="<a/>", local_transaction_id="ltx-xproc",
        )
        assert again.application_id == result.application_id
    finally:
        MockVetisClient.reset()


@pytest.mark.django_db
def test_dead_letter_notify_only_for_new_events():
    """dead_letter_notify каждый час заново уведомлял об одних и тех же событиях."""
    from apps.integration.models import OutboxEvent
    from apps.integration.tasks import dead_letter_notify
    from apps.notifications.models import Notification

    admin = UserFactory(role="admin")

    def make_failed(status=OutboxEvent.EventStatus.DEAD_LETTER):
        return OutboxEvent.objects.create(
            event_type="animal.created", payload={}, tenant=admin.tenant, status=status,
        )

    def count():
        return Notification.objects.filter(user=admin, title="Проблемы обмена с ВетИС").count()

    make_failed()
    dead_letter_notify()
    dead_letter_notify()  # те же события — без повторного уведомления
    assert count() == 1

    make_failed(OutboxEvent.EventStatus.MANUAL)  # новое событие — уведомляем снова
    dead_letter_notify()
    assert count() == 2


@pytest.mark.django_db
def test_dead_letter_notify_retries_when_delivery_fails(monkeypatch):
    """Метка «уведомлено» ставится только после успешной доставки."""
    from apps.integration.models import OutboxEvent
    from apps.integration.tasks import dead_letter_notify
    from apps.notifications import services as notification_services

    admin = UserFactory(role="admin")
    event = OutboxEvent.objects.create(
        event_type="animal.created", payload={}, tenant=admin.tenant,
        status=OutboxEvent.EventStatus.DEAD_LETTER,
    )

    def broken(**kwargs):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(notification_services, "create_notification", broken)
    dead_letter_notify()
    event.refresh_from_db()
    assert event.notified_at is None


@pytest.mark.django_db
def test_admin_settings_rejects_unknown_modules():
    """
    В настройках хозяйства были модули без приложений (species_horse/pig/poultry).
    Неизвестный модуль — ошибка формы, настройки не меняются (раньше
    неизвестные значения молча отбрасывались).
    """
    admin = UserFactory(role="admin")
    client = _web_client(admin)
    resp = client.post("/admin-panel/settings/", {
        "section": "modules", "modules": ["species_mrs", "species_equine", "species_unicorn"],
    }, follow=True)
    admin.tenant.refresh_from_db()
    assert admin.tenant.species_modules == ["species_mrs"]
    assert any("species_unicorn" in str(m) for m in resp.context["messages"])

    client.post("/admin-panel/settings/", {"section": "modules", "modules": ["species_mrs", "species_equine"]})
    admin.tenant.refresh_from_db()
    assert admin.tenant.species_modules == ["species_mrs", "species_equine"]


def test_prod_settings_reject_placeholder_secret_key():
    """
    prod.py: пустой или шаблонный SECRET_KEY — явная ошибка конфигурации.
    Импорт настроек — в отдельном процессе: перезагрузка config.settings.base
    в этом процессе меняла бы глобальное состояние для остальных тестов.
    """
    import os
    import subprocess
    import sys

    from django.conf import settings

    env = {**os.environ, "SECRET_KEY": "change-me-to-random-50-char-string", "ALLOWED_HOSTS": "localhost",
           "SECRET_KEY_FILE": "/nonexistent", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, "-c", "import config.settings.prod"], env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            cwd=settings.BASE_DIR, timeout=60)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr



@pytest.mark.django_db
@override_settings(HERRIOT_ENABLED=True)
def test_outbox_retry_rechecks_status_before_submit(monkeypatch):
    """outbox_retry держал блокировку только на время выборки id и не
    перепроверял статус: событие, уже обработанное другим воркером, уходило
    в ВетИС повторно."""
    from apps.integration import services
    from apps.integration.models import OutboxEvent
    from apps.integration.tasks import outbox_retry

    tenant = TenantFactory()
    first = OutboxEvent.objects.create(event_type="animal.created", payload={}, tenant=tenant)
    second = OutboxEvent.objects.create(event_type="animal.created", payload={}, tenant=tenant)
    submitted = []

    def fake_process(event):
        submitted.append(event.pk)
        # Пока обрабатывается первое, «другой воркер» уже отправил второе
        OutboxEvent.objects.filter(pk=second.pk).update(status=OutboxEvent.EventStatus.AWAITING_RESULT)

    monkeypatch.setattr(services, "process_outbox_event", fake_process)
    assert outbox_retry() == 1
    assert submitted == [first.pk]


@pytest.mark.django_db
def test_favicon_redirects_to_app_icon(client):
    """Браузер сам запрашивает /favicon.ico — раньше на каждой странице был 404."""
    resp = client.get("/favicon.ico")
    assert resp.status_code == 301 and resp["Location"].endswith("pwa/icon-192.svg")
