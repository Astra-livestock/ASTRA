"""
Страницы сайта обращаются к API через fetch() с cookie сессии.

Раньше API по умолчанию принимал только JWT, и страницы камер, CV и
лаборатории получали 401. Сессия работает с проверкой CSRF; токен
страница берёт из <meta name="csrf-token"> (cookie csrftoken — HttpOnly).
"""
import re

import pytest
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory

pytestmark = pytest.mark.django_db

API = ["/api/animals/", "/api/cameras/", "/api/uploaded-videos/", "/api/recordings/",
       "/api/counting-sessions/", "/api/cv/lab/datasets/"]


@pytest.fixture
def admin():
    return UserFactory(role="admin", tenant=AnimalFactory().tenant)


@pytest.mark.parametrize("path", API)
def test_session_reads_api(admin, path):
    client = Client()
    client.force_login(admin)
    assert client.get(path).status_code == 200


def test_session_write_requires_csrf(admin):
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)
    payload = {"name": "Набор", "task_type": "detection"}
    assert client.post("/api/cv/lab/datasets/", payload).status_code == 403

    page = client.get("/cameras/").content.decode()
    token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page).group(1)
    resp = client.post("/api/cv/lab/datasets/", payload, HTTP_X_CSRFTOKEN=token)
    assert resp.status_code != 403, resp.content


def test_anonymous_still_rejected():
    assert Client().get("/api/animals/").status_code == 401
