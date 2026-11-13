"""Команда seed_test_data: демо-данные для стенда."""
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.accounts.models import Tenant, User
from apps.core.models import Animal


def _seed(*args):
    out = StringIO()
    call_command("seed_test_data", *args, stdout=out)
    return out.getvalue()


@pytest.mark.django_db
class TestSeedTestData:
    def test_refuses_without_debug(self, settings):
        settings.DEBUG = False
        with pytest.raises(CommandError, match="testpass123"):
            _seed()

    def test_creates_demo_farm_for_every_role(self, settings):
        settings.DEBUG = True
        out = _seed()
        assert "успешно" in out
        tenant = Tenant.objects.get()
        roles = set(User.objects.filter(tenant=tenant).values_list("role", flat=True))
        assert {"admin", "owner", "vet", "zootech", "accountant", "viewer", "support"} <= roles
        assert User.objects.get(email="owner@astra.local").check_password("testpass123")
        assert Animal.objects.filter(tenant=tenant).count() == 30

    def test_second_run_is_idempotent_for_users(self, settings):
        settings.DEBUG = True
        _seed()
        users = User.objects.count()
        out = _seed()
        assert "уже существует" in out
        assert User.objects.count() == users

    def test_only_if_empty_skips_populated_db(self, settings):
        settings.DEBUG = True
        _seed()
        animals = Animal.objects.count()
        out = _seed("--only-if-empty")
        assert "не загружаются" in out
        assert Animal.objects.count() == animals

    def test_allow_demo_passwords_flag_in_production(self, settings):
        settings.DEBUG = False
        assert "успешно" in _seed("--allow-demo-passwords", "--only-if-empty")

    def test_flush_on_empty_db(self, settings):
        settings.DEBUG = True
        out = _seed("--flush")
        assert "нечего удалять" in out

    def test_flush_and_reseed(self, settings):
        settings.DEBUG = True
        _seed()
        out = _seed("--flush")
        assert "Очистка завершена" in out
        assert Animal.objects.count() == 30

    def test_restores_species_modules_of_existing_farm(self, settings):
        settings.DEBUG = True
        _seed()
        Tenant.objects.update(species_modules=["species_equine"])
        _seed()
        assert set(Tenant.objects.get().species_modules) == {
            "species_mrs", "species_cattle_dairy", "species_cattle_beef"}

    def test_demo_outbox_events_when_queue_empty(self, settings):
        from apps.accounts.management.commands.seed_test_data import Command
        from apps.integration.models import OutboxEvent

        settings.DEBUG = True
        _seed()
        OutboxEvent.objects.all().delete()
        cmd = Command(stdout=StringIO())
        cmd.tenant = Tenant.objects.get()
        cmd._create_outbox_events()
        assert OutboxEvent.objects.filter(tenant=cmd.tenant).exists()

    def test_economy_sections_are_consistent(self, settings, tmp_path):
        from apps.cis.models import GovExportJob
        from apps.feed.models import FeedStockBalance
        from apps.finance.models import CostEntry, RevenueEntry
        from apps.iot.models import TelemetryRecord
        from apps.rations.models import FeedingRecord

        settings.DEBUG, settings.MEDIA_ROOT = True, str(tmp_path)
        _seed()
        tenant = Tenant.objects.get()
        assert FeedingRecord.objects.filter(tenant=tenant).count() == 7
        # корм выдан со склада, затраты на выдачи попали в финансы
        assert FeedStockBalance.objects.filter(tenant=tenant, quantity__gt=0).count() >= 3
        assert CostEntry.objects.filter(tenant=tenant, source_type="feeding_record").count() == 7
        assert RevenueEntry.objects.filter(tenant=tenant).count() == 3
        assert TelemetryRecord.objects.filter(tenant=tenant).count() == 96
        assert GovExportJob.objects.get(tenant=tenant).status == GovExportJob.Status.READY
        out = _seed()  # повтор ничего не дублирует
        assert "пропуск" in out and FeedingRecord.objects.filter(tenant=tenant).count() == 7
        _seed("--flush")  # корма, рационы, финансы пересоздаются; телеметрия неизменяема и остаётся
        assert FeedingRecord.objects.filter(tenant=tenant).count() == 7
        assert TelemetryRecord.objects.filter(tenant=tenant).count() == 96
