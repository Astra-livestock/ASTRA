"""Демо-стенд не выглядит рабочей системой и не виден из сети фермы.

Без .env compose включает демо (пароль testpass123 известен всем): сайт
публикуется только на 127.0.0.1, а на страницах — плашка «Демо-режим».
"""
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory

BANNER = "demo-banner"
ROOT = Path(settings.BASE_DIR)


@pytest.mark.django_db
class TestDemoBanner:
    PAGES = ("/accounts/login/", "/accounts/register/")

    def test_hidden_on_working_server(self, client):
        for url in self.PAGES:
            assert BANNER not in client.get(url).content.decode()
        client.force_login(UserFactory(role="admin"))
        assert BANNER not in client.get("/").content.decode()

    @override_settings(DEMO_MODE=True)
    def test_shown_on_every_page_in_demo(self, client):
        for url in self.PAGES:
            body = client.get(url).content.decode()
            assert BANNER in body and "Демо-режим." in body
        client.force_login(UserFactory(role="admin"))
        assert BANNER in client.get("/").content.decode()

    @override_settings(DEMO_MODE=True)
    def test_translated(self, client):
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        body = client.get("/accounts/login/").content.decode()
        assert "Demo mode." in body
        assert "docs/en/DEPLOYMENT.md" in body


# MQTT по TLS (8883, логин и пароль) принимает датчики из сети фермы намеренно
OPEN_TO_NETWORK = {"${MQTT_TLS_PORT:-8883}:8883"}


def test_compose_publishes_ports_on_localhost_by_default():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    published = [m for m in re.findall(r'^\s+- "([^"]+:\d+)"$', compose, re.M) if "/" not in m]
    assert len(published) >= 5, published
    for mapping in published:
        assert mapping in OPEN_TO_NETWORK or mapping.startswith(("${WEB_BIND:-127.0.0.1}:",
                                                                 "${SEAWEEDFS_BIND:-127.0.0.1}:",
                                                                 "${MQTT_TCP_BIND:-127.0.0.1}:")), mapping
    for port in ("HTTP_PORT", "HTTPS_PORT"):
        assert f'"${{WEB_BIND:-127.0.0.1}}:${{{port}:-' in compose


def test_env_template_opens_site_to_farm_network():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^WEB_BIND=0\.0\.0\.0$", env, re.M)
    assert re.search(r"^DEMO_DATA=false$", env, re.M)
