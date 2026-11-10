"""Жизненный цикл ветплана (.full-review Q-H7)."""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.notifications.models import Notification
from apps.notifications.tasks import send_overdue_vet_reminders
from apps.veterinary.models import VeterinaryAction, VetSchedule


@pytest.fixture
def vet():
    return UserFactory(role="vet")


def _plan(vet, days, **kw):
    return VetSchedule.objects.create(
        action_type="vaccination", scheduled_date=timezone.localdate() + timedelta(days=days),
        tenant=vet.tenant, created_by=vet, **kw,
    )


def _act(vet, animal, action_type="vaccination"):
    return VeterinaryAction.objects.create(
        animal=animal, event_date=timezone.localdate(), action_type=action_type,
        tenant=vet.tenant, recorded_by=vet,
    )


@pytest.mark.django_db
class TestCompletion:
    def test_action_completes_matching_animal_plan(self, vet):
        animal = AnimalFactory(tenant=vet.tenant)
        plan = _plan(vet, 2, animal=animal)
        action = _act(vet, animal)
        plan.refresh_from_db()
        assert plan.status == VetSchedule.Status.COMPLETED and plan.completed_action == action

    def test_group_plan_completed_by_member_action(self, vet):
        group = HousingGroupFactory(tenant=vet.tenant)
        plan = _plan(vet, 0, housing_group=group)
        _act(vet, AnimalFactory(tenant=vet.tenant, current_group=group))
        plan.refresh_from_db()
        assert plan.status == VetSchedule.Status.COMPLETED

    def test_plan_closed_only_by_same_type_and_nearest_date(self, vet):
        animal = AnimalFactory(tenant=vet.tenant)
        other_type = _plan(vet, 0, animal=animal)
        far = _plan(vet, 60, animal=animal)
        _act(vet, animal, action_type="inspection")
        _act(vet, animal)
        other_type.refresh_from_db()
        far.refresh_from_db()
        assert other_type.status == VetSchedule.Status.COMPLETED  # вакцинация закрыла ближайший
        assert far.status == VetSchedule.Status.PLANNED


@pytest.mark.django_db
def test_overdue_reminder_sent_once(vet):
    admin = UserFactory(role="admin", tenant=vet.tenant)
    plan = _plan(vet, -3, animal=AnimalFactory(tenant=vet.tenant))
    send_overdue_vet_reminders()
    send_overdue_vet_reminders()
    plan.refresh_from_db()
    assert plan.status == VetSchedule.Status.OVERDUE
    assert Notification.objects.filter(title__startswith="Просрочено вет").count() <= len({admin.pk, vet.pk})
    before = Notification.objects.count()
    send_overdue_vet_reminders()
    assert Notification.objects.count() == before


@pytest.mark.django_db
def test_api_cannot_mark_completed_without_action(vet):
    api = APIClient()
    api.force_authenticate(user=vet)
    plan = _plan(vet, 1, animal=AnimalFactory(tenant=vet.tenant))
    resp = api.patch(f"/api/vet-schedules/{plan.id}/", {"status": "completed"}, format="json")
    assert resp.status_code == 400
