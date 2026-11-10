"""
Аналитика (.full-review T-M5): проверяются значения, а не только наличие
ответа — средний вес, состав стада, учёт отменённых событий и чужих хозяйств.
"""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import (
    AnimalFactory,
    BreedFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)
from apps.events.models import WeighingRecord


@pytest.mark.django_db
class TestAnalyticsAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.client.force_authenticate(user=self.admin)
        # Даты привязаны к началу месяца: тест не зависит от того, какой сегодня день
        self.this_month = timezone.localdate().replace(day=1)
        self.prev_month = (self.this_month - timedelta(days=1)).replace(day=1)

    def _animal(self, **kwargs):
        return AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed, **kwargs)

    def _weigh(self, animal, weight, day):
        return WeighingRecord.objects.create(animal=animal, event_date=day, weight=weight,
                                             tenant=self.tenant, recorded_by=self.admin)

    def test_herd_composition_counts_only_own_tenant(self):
        self._animal()
        self._animal()
        self._animal(status="sold")
        AnimalFactory(species=self.species)  # чужое хозяйство
        data = self.client.get("/api/analytics/herd/").json()
        assert data["total"] == 3
        assert data["by_species"] == [
            {"species__name": self.species.name, "species__code": self.species.code, "count": 3},
        ]
        assert {row["status"]: row["count"] for row in data["by_status"]} == {"active": 2, "sold": 1}

    def test_weight_averages_by_month_and_species(self):
        a, b = self._animal(), self._animal()
        self._weigh(a, 40, self.prev_month)
        self._weigh(a, 50, self.this_month)
        self._weigh(b, 70, self.this_month)
        data = self.client.get("/api/analytics/weights/").json()
        assert data["monthly"] == [
            {"month": self.prev_month.isoformat(), "avg_weight": 40.0, "count": 1},
            {"month": self.this_month.isoformat(), "avg_weight": 60.0, "count": 2},
        ]
        assert data["by_species"] == [
            {"animal__species__name": self.species.name, "avg_weight": pytest.approx(53.333, abs=0.01), "count": 3},
        ]

    def test_corrected_weighing_counts_once_with_new_value(self):
        """Q-H1: исходное (заменённое) событие не попадает в аналитику."""
        animal = self._animal()
        original = self._weigh(animal, 40, self.this_month)
        resp = self.client.post(f"/api/weighings/{original.pk}/correct/", {"weight": "44.0"}, format="json")
        assert resp.status_code == 201
        monthly = self.client.get("/api/analytics/weights/").json()["monthly"]
        assert monthly == [{"month": self.this_month.isoformat(), "avg_weight": 44.0, "count": 1}]
        summary = self.client.get("/api/analytics/events/").json()["summary"]
        assert summary["weighings"] == 1

    def test_cancelled_weighing_is_excluded(self):
        animal = self._animal()
        original = self._weigh(animal, 40, self.this_month)
        assert self.client.post(f"/api/weighings/{original.pk}/cancel/", {}, format="json").status_code == 201
        assert self.client.get("/api/analytics/weights/").json()["monthly"] == []
        assert self.client.get("/api/analytics/events/").json()["summary"] == {
            "weighings": 0, "transfers": 0, "cullings": 0, "vet_actions": 0,
        }

    def test_group_occupancy(self):
        group = HousingGroupFactory(tenant=self.tenant, species=self.species,
                                    location=LocationFactory(tenant=self.tenant), capacity=20)
        self._animal(current_group=group)
        self._animal(current_group=group, status="sold")  # выбывшие не занимают место
        groups = self.client.get("/api/analytics/groups/").json()["groups"]
        assert len(groups) == 1
        assert (groups[0]["animal_count"], groups[0]["capacity"], groups[0]["occupancy_pct"]) == (1, 20, 5.0)

    def test_viewer_can_access_analytics(self):
        self._animal()
        self.client.force_authenticate(user=UserFactory(role="viewer", tenant=self.tenant))
        resp = self.client.get("/api/analytics/herd/")
        assert resp.status_code == 200 and resp.json()["total"] == 1

    def test_support_cannot_access_analytics(self):
        self.client.force_authenticate(user=UserFactory(role="support", tenant=self.tenant))
        assert self.client.get("/api/analytics/herd/").status_code == 403
