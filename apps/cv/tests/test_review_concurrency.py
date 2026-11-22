"""
Решение проверки подсчёта под нагрузкой на настоящей PostgreSQL: потоки с
отдельными соединениями, transaction=True — без обёртки теста в транзакцию.
Блокировка строки сессии (_lock_for_review) должна пропустить только одно решение.
"""
import threading
import time

import pytest
from django.db import connection
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import SpeciesFactory
from apps.cv import services
from apps.cv.models import CountingCorrection, CountingSession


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
def test_parallel_review_decisions_complete_session_once(monkeypatch):
    """Два проверяющих одновременно подтверждают одну сессию: проходит одно
    решение, второе получает 400, в журнале одна запись решения."""
    tenant = TenantFactory()
    reviewers = [UserFactory(tenant=tenant, role="admin") for _ in range(2)]
    camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
    session = CountingSession.objects.create(
        tenant=tenant, camera=camera, species=SpeciesFactory(), operator=UserFactory(tenant=tenant),
        status=CountingSession.Status.AWAITING_REVIEW, raw_count_in=10, raw_count_out=0,
        zone_config={"line": [[0, 10], [100, 10]]},
    )

    real_lock = services._lock_for_review

    def slow_lock(*args, **kwargs):  # держим блокировку дольше, чтобы второй запрос её ждал
        locked = real_lock(*args, **kwargs)
        time.sleep(0.5)
        return locked

    monkeypatch.setattr(services, "_lock_for_review", slow_lock)

    def decide(i):
        client = APIClient()
        client.force_authenticate(reviewers[i])
        url = reverse("counting-session-confirm", args=[session.pk])
        return client.post(url, {}, format="json").status_code

    codes = sorted(_run_parallel(2, decide))
    assert codes == [201, 400]
    assert CountingCorrection.objects.filter(session=session).count() == 1
    session.refresh_from_db()
    assert session.status == CountingSession.Status.COMPLETED
    assert session.reviewer_id in {r.id for r in reviewers}
