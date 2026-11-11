"""
Запуск MQTT-консьюмера (Phase 3 §B).

Поднимается отдельным контейнером `mqtt-consumer` в docker-compose.
SIGTERM от Docker → graceful shutdown → mqtt.disconnect().

Локально:
    DJANGO_SETTINGS_MODULE=config.settings.dev python manage.py run_mqtt_consumer

В compose: см. service `mqtt-consumer` (профиль `mqtt`).
"""
from __future__ import annotations

import signal
import sys

import structlog
from django.core.management.base import BaseCommand

from apps.iot.mqtt.consumer import MQTTConsumer

logger = structlog.get_logger(__name__)


class Command(BaseCommand):
    help = "Запустить MQTT-консьюмер для приёма телеметрии (Phase 3 §B)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--client-id",
            default="farm-app-consumer",
            help="MQTT client_id. По умолчанию farm-app-consumer.",
        )

    def handle(self, *args, **options):
        consumer = MQTTConsumer(client_id=options["client_id"])

        # Graceful shutdown по SIGTERM (Docker stop) и SIGINT (Ctrl+C).
        def _shutdown(signum, frame):
            logger.info("mqtt_consumer_received_signal", signal=signum)
            consumer.shutdown()
            sys.exit(0)

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)

        consumer.start()
