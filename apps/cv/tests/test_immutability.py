"""Immutability / audit-trail тесты иммутабельных сущностей apps.cv.

Политика коррекций (см. docstring apps/cv/models.py): результаты модели нельзя
редактировать после создания — только через manual_override / CountingCorrection.
CountingCorrection-иммутабельность уже покрыта в test_services.py; здесь —
HealthAssessment, CountingEvent и цепочка override на уровне модели.
"""
from __future__ import annotations

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.cv.models import CountingEvent, HealthAssessment
from apps.cv.tests.factories import (
    CountingSessionFactory,
    HealthAssessmentFactory,
)

pytestmark = pytest.mark.django_db


class TestHealthAssessmentImmutable:
    def _make(self, tenant):
        sp = SpeciesFactory()
        animal = AnimalFactory(tenant=tenant, species=sp)
        return HealthAssessmentFactory(tenant=tenant, species=sp, animal=animal)

    def test_score_field_is_immutable(self):
        t = TenantFactory()
        ha = self._make(t)
        ha.score = 5  # был 3
        with pytest.raises(ValueError):
            ha.save()

    def test_explanation_field_is_immutable(self):
        t = TenantFactory()
        ha = self._make(t)
        ha.explanation = "подменённое объяснение"
        with pytest.raises(ValueError):
            ha.save()

    def test_delete_is_forbidden(self):
        t = TenantFactory()
        ha = self._make(t)
        with pytest.raises(ValueError):
            ha.delete()

    def test_override_creates_child_keeping_original(self):
        """Override = новый объект с parent_assessment; оригинал не мутируется."""
        t = TenantFactory()
        original = self._make(t)
        override = HealthAssessment.objects.create(
            tenant=t,
            species=original.species,
            animal=original.animal,
            score=4,
            confidence=1.0,
            explanation="экспертная коррекция",
            source=HealthAssessment.Source.MANUAL_OVERRIDE,
            manual_override=True,
            parent_assessment=original,
            assessed_at=timezone.now(),
        )
        assert override.pk != original.pk
        assert override.parent_assessment_id == original.pk
        # Оригинал по-прежнему иммутабелен.
        original.score = 1
        with pytest.raises(ValueError):
            original.save()


class TestCountingEventImmutable:
    def _session(self, tenant):
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=tenant)
        return CountingSessionFactory(tenant=tenant, camera=cam, species=sp)

    def _event(self, tenant):
        cs = self._session(tenant)
        return CountingEvent.objects.create(
            tenant=tenant,
            session=cs,
            direction=CountingEvent.Direction.IN,
            track_id="track-1",
            confidence=0.5,
            bbox_json={"x": 0, "y": 0, "w": 10, "h": 10},
            occurred_at=timezone.now(),
        )

    def test_confidence_is_immutable(self):
        t = TenantFactory()
        ev = self._event(t)
        ev.confidence = 0.99
        with pytest.raises(ValueError):
            ev.save()

    def test_direction_is_immutable(self):
        t = TenantFactory()
        ev = self._event(t)
        ev.direction = CountingEvent.Direction.OUT
        with pytest.raises(ValueError):
            ev.save()
