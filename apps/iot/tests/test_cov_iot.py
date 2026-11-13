"""
IoT, оставшиеся ветки: жизненный цикл MQTT-консьюмера с подменённым клиентом
paho (настройка, подписка, переподключение, остановка), команда запуска,
выдача пароля устройству, админка телеметрии, модели и фильтры API.
"""
import io
import signal
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.admin.sites import site
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.iot.management.commands import mosquitto_provision
from apps.iot.models import IoTDevice, TelemetryRecord
from apps.iot.mqtt import consumer as consumer_mod
from apps.iot.mqtt.topics import parse_telemetry_topic
from apps.iot.tests.factories import IoTDeviceFactory, TelemetryRecordFactory


@pytest.fixture
def paho():
    client = mock.Mock()
    with mock.patch.object(consumer_mod.mqtt, "Client", return_value=client):
        yield client


class TestConsumerLifecycle:
    def test_configure_with_auth_and_tls(self, paho, settings):
        settings.MQTT_USERNAME, settings.MQTT_PASSWORD = "u", "p"
        consumer = consumer_mod.MQTTConsumer(use_tls=True, ca_path="ca.pem")
        paho.username_pw_set.assert_called_once_with("u", "p")
        paho.tls_set.assert_called_once_with(ca_certs="ca.pem")
        assert consumer.client.on_message == consumer._on_message

    def test_start_interrupt_and_shutdown_once(self, paho, settings):
        settings.MQTT_USERNAME = settings.MQTT_PASSWORD = ""
        paho.loop_forever.side_effect = KeyboardInterrupt
        paho.disconnect.side_effect = OSError("already closed")
        consumer = consumer_mod.MQTTConsumer()
        consumer.start()
        consumer.shutdown()
        paho.connect.assert_called_once()
        paho.disconnect.assert_called_once()

    def test_callbacks(self, paho):
        consumer = consumer_mod.MQTTConsumer()
        consumer._on_connect(paho, None, None, SimpleNamespace(is_failure=True, __ne__=lambda s, o: True))
        paho.subscribe.assert_not_called()
        consumer._on_connect(paho, None, None, 0)
        assert paho.subscribe.call_args.args[0].endswith("/telemetry/+")
        consumer._on_disconnect(paho, None, None, "lost")
        consumer._on_disconnect(paho, None, None, 0)
        with mock.patch.object(consumer, "_handle_message", side_effect=RuntimeError("bug")):
            consumer._on_message(paho, None, SimpleNamespace(topic="t", payload=b"{}"))

    def test_empty_topic_segment(self):
        assert parse_telemetry_topic("farm//devices/d1/telemetry/weight") is None


class TestRunCommand:
    def test_installs_signal_handlers_and_shuts_down(self):
        fake = mock.Mock()
        handlers = {}
        with mock.patch("apps.iot.management.commands.run_mqtt_consumer.MQTTConsumer", return_value=fake), \
                mock.patch("signal.signal", side_effect=lambda sig, fn: handlers.setdefault(sig, fn)):
            call_command("run_mqtt_consumer", "--client-id", "test")
        fake.start.assert_called_once()
        with pytest.raises(SystemExit):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        fake.shutdown.assert_called_once()


@pytest.mark.django_db
class TestProvisionPassword:
    def run(self, tmp_path, **kw):
        device = IoTDeviceFactory(external_id="scale-7")
        out = io.StringIO()
        call_command("mosquitto_provision", tenant=str(device.tenant_id), external_id="scale-7",
                     passwd_file=str(tmp_path / "passwd"), aclfile=str(tmp_path / "acl"), stdout=out, **kw)
        return out.getvalue()

    def test_generated_and_stdin_password(self, tmp_path):
        with mock.patch.object(mosquitto_provision, "mosquitto_password_hash", return_value="$7$hash"):
            text = self.run(tmp_path, password="", print_password=True)
            assert "СГЕНЕРИРОВАННЫЙ ПАРОЛЬ" in text
            with mock.patch("sys.stdin", io.StringIO("secret\n")):
                self.run(tmp_path / "2", password="-")

    def test_failed_write_removes_temp_file(self, tmp_path):
        target = tmp_path / "passwd"
        with mock.patch("os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
            mosquitto_provision._atomic_write(target, "x", mode=0o640)
        assert list(tmp_path.iterdir()) == []

    def test_chown_is_attempted_when_available(self, tmp_path):
        with mock.patch.object(mosquitto_provision.os, "chown", create=True, side_effect=PermissionError):
            mosquitto_provision._atomic_write(tmp_path / "f", "x", mode=0o640)
        assert (tmp_path / "f").read_text() == "x"


@pytest.mark.django_db
class TestModelsAdminApi:
    def test_str_clean_and_admin(self, rf):
        device = IoTDeviceFactory(name="Весы")
        record = TelemetryRecordFactory(device=device, tenant=device.tenant, measured_at=timezone.now())
        assert "Весы" in str(device) and "weight_kg=" in str(record)
        record.value_numeric, record.value_text = None, ""
        with pytest.raises(ValidationError):
            record.clean()
        model_admin = site._registry[TelemetryRecord]
        request = rf.get("/")
        assert not model_admin.has_add_permission(request) and not model_admin.has_delete_permission(request)
        assert model_admin.has_change_permission(request)

    def test_api_filters(self):
        device = IoTDeviceFactory()
        TelemetryRecordFactory(device=device, tenant=device.tenant, measured_at=timezone.now())
        api = APIClient()
        api.force_authenticate(UserFactory(role="admin", tenant=device.tenant))
        devices = api.get("/api/iot/devices/", {"type": device.device_type, "status": device.status}).json()
        assert devices["count"] == 1
        query = {"device": str(device.pk), "metric": "weight_kg"}
        assert api.get("/api/iot/telemetry/", query).json()["count"] == 1
        resp = api.patch(f"/api/iot/devices/{device.pk}/", {"name": "Новое имя"}, format="json")
        assert resp.status_code == 200 and IoTDevice.objects.get(pk=device.pk).name == "Новое имя"


@pytest.mark.django_db
def test_telemetry_period_filters_and_no_tenant():
    device = IoTDeviceFactory()
    now = timezone.now()
    TelemetryRecordFactory(device=device, tenant=device.tenant, measured_at=now)
    api = APIClient()
    api.force_authenticate(UserFactory(role="admin", tenant=device.tenant))
    hour = timedelta(hours=1)
    query = {"since": (now - hour).isoformat(), "until": (now + hour).isoformat()}
    assert api.get("/api/iot/telemetry/", query).json()["count"] == 1
    api.force_authenticate(UserFactory(role="admin", tenant=None))
    assert api.get("/api/iot/telemetry/").json()["count"] == 0


@pytest.mark.django_db
class TestWebPages:
    def client_for(self, tenant):
        from django.test import Client

        client = Client()
        client.force_login(UserFactory(role="admin", tenant=tenant))
        return client

    def test_list_filters_and_no_tenant(self):
        device = IoTDeviceFactory(name="Весы-7", status="active", last_seen_at=timezone.now() - timedelta(hours=3))
        client = self.client_for(device.tenant)
        resp = client.get("/iot/devices/", {"type": device.device_type, "status": "active", "q": "весы"})
        assert list(resp.context["devices"]) == [device] and resp.context["silent_count"] == 1
        assert self.client_for(None).get("/iot/devices/").context["silent_count"] == 0

    @pytest.mark.parametrize(("age", "expected"), [(None, "unknown"), (timedelta(hours=2), "danger"),
                                                    (timedelta(minutes=10), "warning"), (timedelta(0), "ok")])
    def test_detail_freshness(self, age, expected):
        device = IoTDeviceFactory(last_seen_at=None if age is None else timezone.now() - age)
        resp = self.client_for(device.tenant).get(f"/iot/devices/{device.pk}/")
        assert resp.context["freshness"] == expected
