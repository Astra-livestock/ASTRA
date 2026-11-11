"""Factory-boy фабрики для apps.cv."""
from datetime import UTC, datetime

import factory

from apps.cv.models import CountingSession, HealthAssessment, ModelVersion


class ModelVersionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ModelVersion

    name = factory.Sequence(lambda n: f"model-{n}")
    task = ModelVersion.Task.DETECTION
    version = "1.0.0"
    framework = "heuristic"
    is_baseline = True
    status = ModelVersion.Status.DRAFT


class CountingSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CountingSession

    direction = CountingSession.Direction.INTO_PEN
    status = CountingSession.Status.DRAFT


class HealthAssessmentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = HealthAssessment

    score = 3
    confidence = 0.5
    explanation = "Тестовая оценка"
    source = HealthAssessment.Source.BASELINE_HEURISTIC
    assessed_at = factory.LazyFunction(lambda: datetime.now(UTC))
