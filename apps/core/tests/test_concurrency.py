"""
Конкурентность на настоящей PostgreSQL (.full-review T-M4): потоки с
отдельными соединениями, transaction=True — без обёртки теста в транзакцию.
"""
import threading
import time
from datetime import date

import pytest
from django.db import connection
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory
from apps.events.models import WeighingRecord
from apps.integration.models import OutboxEvent


def _run_parallel(n, target):
    """Запустить target(i) в n потоках одновременно; вернуть результаты по индексу."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        try:
            barrier.wait()
            results[i] = target(i)
        finally:
            connection.close()  # у каждого потока своё соединение

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return results


@pytest.mark.django_db(transaction=True)
def test_parallel_corrections_do_not_branch_chain(monkeypatch):
    """Два одновременных /correct/ одного события: одна коррекция, второй — 400."""
    from apps.core import services

    user = UserFactory(role="admin")
    animal = AnimalFactory(tenant=user.tenant)
    original = WeighingRecord.objects.create(animal=animal, event_date=date.today(), weight=40,
                                             tenant=user.tenant, recorded_by=user)

    real_mark = services.mark_corrected

    def slow_mark(*args, **kwargs):  # расширяем окно гонки
        time.sleep(0.5)
        return real_mark(*args, **kwargs)

    monkeypatch.setattr(services, "mark_corrected", slow_mark)

    def correct(i):
        client = APIClient()
        client.force_authenticate(user)
        return client.post(f"/api/weighings/{original.pk}/correct/", {"weight": f"4{i + 1}.0"},
                           format="json").status_code

    codes = sorted(_run_parallel(2, correct))
    assert codes == [201, 400]
    assert WeighingRecord.objects.filter(correction_of=original).count() == 1
    assert WeighingRecord.objects.filter(animal=animal, is_effective=True).count() == 1


@pytest.mark.django_db(transaction=True)
def test_outbox_event_claimed_by_exactly_one_worker():
    """Аренда события (_claim) — условный UPDATE: из 4 воркеров побеждает один."""
    from django.utils import timezone

    from apps.integration.tasks import _claim, _ready_filter

    user = UserFactory()
    event = OutboxEvent.objects.create(event_type="weighing.created", payload={}, tenant=user.tenant)
    now = timezone.now()

    def claim(i):
        ready = OutboxEvent.objects.filter(pk=event.pk, status=OutboxEvent.EventStatus.PENDING).filter(
            _ready_filter(now))
        return _claim(ready, "next_retry_at")

    assert sorted(_run_parallel(4, claim)) == [False, False, False, True]


@pytest.mark.django_db(transaction=True)
def test_parallel_import_of_same_file_creates_each_animal_once():
    """Два одновременных импорта одного файла (с новой породой): каждое животное
    создаётся один раз, второй импорт получает ошибки строк, а не падение."""
    from apps.core.importers import RawAnimal, import_rows
    from apps.core.models import Animal, Breed
    from apps.core.tests.factories import SpeciesFactory

    user = UserFactory()
    species = SpeciesFactory()
    rows = [RawAnimal(row=i, inventory_number=f"P-{i}", name="", species=species.code,
                      breed="Новая порода", sex="female", date_of_birth="2024-01-01") for i in range(1, 21)]

    results = _run_parallel(2, lambda i: import_rows(rows, user.tenant))
    created = sum(r[0] for r in results)
    errors = sum(len(r[1]) for r in results)
    assert created == 20 and errors == 20
    assert Animal.objects.filter(tenant=user.tenant).count() == 20
    assert Breed.objects.filter(species=species, name="Новая порода").count() == 1
