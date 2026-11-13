"""
Фабрика клиентов ВетИС — единая точка инстанцирования по settings.VETIS_ENV.

Логика:
    VETIS_ENV=mock → MockVetisClient (in-process)
    VETIS_ENV=t2   → SoapVetisClient → api2.vetrf.ru:8002 (тестовый контур)
    VETIS_ENV=prod → SoapVetisClient → api.vetrf.ru       (продакшн)

Параметры подключения берутся из:
    VETIS_BASE_URL, VETIS_USERNAME, VETIS_PASSWORD,
    VETIS_API_KEY, VETIS_ISSUER_ID, VETIS_TIMEOUT.

Для обратной совместимости поддерживаются HERRIOT_* алиасы.

Кэш клиентов on-process — клиент thread-safe по умолчанию (httpx Client
создаётся per-request внутри submit/poll). Глобальный singleton на процесс
оправдан, потому что креды редко меняются на ходу.
"""
from __future__ import annotations

import threading

from django.conf import settings
from django.utils.translation import gettext

from .base import VetisClient
from .mock_client import MockVetisClient
from .soap_client import SoapVetisClient

_LOCK = threading.Lock()
_CLIENTS: dict[str, VetisClient] = {}


def get_vetis_client(*, refresh: bool = False) -> VetisClient:
    """
    Получить клиент ВетИС. Кэшируется по settings.VETIS_ENV.

    refresh=True — выкинуть кэш и пересоздать (например, после изменения
    конфигурации в админке).
    """
    env = _get_setting("VETIS_ENV", default="mock").lower()

    with _LOCK:
        if refresh:
            _CLIENTS.clear()
        client = _CLIENTS.get(env)
        if client is not None:
            return client
        client = _build_client(env)
        _CLIENTS[env] = client
        return client


def reset_vetis_client_cache():
    """Очистить кэш клиентов (вызывается из тестов и из admin-action)."""
    with _LOCK:
        _CLIENTS.clear()


def _build_client(env: str) -> VetisClient:
    if env == "mock":
        scenario = _get_setting("VETIS_MOCK_SCENARIO", default="happy")
        return MockVetisClient(scenario=scenario)

    if env not in ("t2", "prod"):
        raise ValueError(
            f"VETIS_ENV='{env}' invalid. Allowed: mock, t2, prod"
        )

    base_url = _get_setting(
        "VETIS_BASE_URL",
        legacy="HERRIOT_BASE_URL",
        default="",
    )
    username = _get_setting("VETIS_USERNAME", legacy="HERRIOT_API_LOGIN", default="")
    password = _get_setting("VETIS_PASSWORD", default="")
    api_key = _get_setting("VETIS_API_KEY", legacy="HERRIOT_API_KEY", default="")
    issuer_id = _get_setting("VETIS_ISSUER_ID", legacy="HERRIOT_ISSUER_ID", default="")
    timeout = int(_get_setting("VETIS_TIMEOUT", legacy="HERRIOT_TIMEOUT", default=30) or 30)

    missing = [
        name for name, val in [
            ("VETIS_BASE_URL", base_url),
            ("VETIS_USERNAME", username),
            ("VETIS_PASSWORD", password),
            ("VETIS_API_KEY", api_key),
            ("VETIS_ISSUER_ID", issuer_id),
        ]
        if not val
    ]
    if missing:
        raise RuntimeError(
            gettext('VETIS_ENV={env}, но не заданы: {join}. Заполните .env или используйте VETIS_ENV=mock.').format(env=env, join=', '.join(missing))
        )

    return SoapVetisClient(
        base_url=base_url,
        username=username,
        password=password,
        api_key=api_key,
        issuer_id=issuer_id,
        timeout=timeout,
    )


def _get_setting(name: str, *, legacy: str | None = None, default=None):
    """Прочитать setting с поддержкой legacy-алиаса (HERRIOT_*)."""
    val = getattr(settings, name, None)
    if val:
        return val
    if legacy:
        legacy_val = getattr(settings, legacy, None)
        if legacy_val:
            return legacy_val
    return default
