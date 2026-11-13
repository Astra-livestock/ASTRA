"""
Транспорт ВетИС: SOAP-клиент поверх подменённого HTTP (успех, коды ошибок,
таймауты), фабрика клиентов по VETIS_ENV, симулятор (сбой кэша, сценарии,
окно reconciliation) и классы ошибок.
"""
from datetime import UTC, datetime
from unittest import mock

import httpx
import pytest

from apps.integration.transport import factory, mock_client, soap_client
from apps.integration.transport.base import ChangeRecord, VetisClient
from apps.integration.transport.exceptions import (
    VetisAuthError,
    VetisFault,
    VetisTransportError,
    VetisTTLExpired,
    VetisValidationError,
)
from apps.integration.transport.mock_client import MockVetisClient
from apps.integration.transport.soap_client import SoapVetisClient

REAL_CLIENT = httpx.Client
NS = 'xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:ns="http://api.vetrf.ru/schema/cdm/application"'
SUBMIT_OK = (f'<soap:Envelope {NS}><soap:Body><ns:submitApplicationResponse>'
             '<ns:applicationId>APP-1</ns:applicationId></ns:submitApplicationResponse></soap:Body></soap:Envelope>')
RECEIVE_OK = (f'<soap:Envelope {NS}><soap:Body><ns:receiveApplicationResultResponse>'
              '<ns:applicationStatus>COMPLETED</ns:applicationStatus></ns:receiveApplicationResultResponse>'
              '</soap:Body></soap:Envelope>')


def soap(**kw):
    return SoapVetisClient(base_url="https://vetis.test/", username="u", password="p", api_key="k",
                           issuer_id="i", **kw)


def http(handler):
    """Подменить httpx.Client внутри SOAP-клиента на клиент с MockTransport."""
    transport = httpx.MockTransport(handler)
    return mock.patch.object(soap_client.httpx, "Client", lambda **kw: REAL_CLIENT(transport=transport))


class TestSoapClient:
    def test_requires_base_url_and_custom_path(self):
        with pytest.raises(ValueError):
            SoapVetisClient(base_url="", username="", password="", api_key="", issuer_id="")
        assert soap(ams_path="/ams").AMS_PATH == "/ams"

    def test_submit_and_poll(self):
        seen = []

        def handler(request):
            seen.append((str(request.url), request.headers["SOAPAction"]))
            body = SUBMIT_OK if "submit" in request.headers["SOAPAction"] else RECEIVE_OK
            return httpx.Response(200, text=body)

        with http(handler):
            client = soap()
            assert client.submit(operation_code="AMS.HRT.1.RegisterAnimal", body_xml="<a/>",
                                 local_transaction_id="ltx-1").application_id == "APP-1"
            result = client.poll("APP-1")
        assert result.state == "COMPLETED" and result.is_terminal
        assert seen[0][0] == "https://vetis.test" + SoapVetisClient.AMS_PATH

    @pytest.mark.parametrize("status,error", [(401, VetisAuthError), (400, VetisValidationError),
                                              (503, VetisTransportError), (302, VetisFault)])
    def test_http_errors(self, status, error):
        with http(lambda request: httpx.Response(status, text="nope")), pytest.raises(error):
            soap().poll("APP-1")

    @pytest.mark.parametrize("exc", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")])
    def test_network_errors(self, exc):
        def handler(request):
            raise exc

        with http(handler), pytest.raises(VetisTransportError):
            soap().poll("APP-1")

    def test_healthcheck(self):
        with http(lambda request: httpx.Response(405)):
            assert soap().healthcheck()

        def down(request):
            raise httpx.ConnectError("down")

        with http(down):
            assert not soap().healthcheck()


class TestFactory:
    @pytest.fixture(autouse=True)
    def clean_cache(self):
        factory.reset_vetis_client_cache()
        yield
        factory.reset_vetis_client_cache()

    def test_mock_is_cached(self, settings):
        settings.VETIS_ENV = "MOCK"
        settings.VETIS_MOCK_SCENARIO = "reject"
        client = factory.get_vetis_client()
        assert isinstance(client, MockVetisClient) and client.default_scenario == "reject"
        assert factory.get_vetis_client() is client
        assert factory.get_vetis_client(refresh=True) is not client

    def test_soap_from_settings_and_legacy_aliases(self, settings):
        settings.VETIS_ENV = "t2"
        settings.VETIS_BASE_URL = ""
        settings.HERRIOT_BASE_URL = "https://api2.vetrf.ru:8002"
        settings.VETIS_USERNAME, settings.VETIS_PASSWORD = "u", "p"
        settings.VETIS_API_KEY, settings.VETIS_ISSUER_ID, settings.VETIS_TIMEOUT = "k", "i", "12"
        client = factory.get_vetis_client()
        assert isinstance(client, SoapVetisClient)
        assert (client.base_url, client.timeout) == ("https://api2.vetrf.ru:8002", 12)

    def test_misconfiguration(self, settings):
        settings.VETIS_ENV = "staging"
        with pytest.raises(ValueError):
            factory.get_vetis_client()
        settings.VETIS_ENV = "prod"
        settings.VETIS_PASSWORD = ""
        with pytest.raises(RuntimeError, match="VETIS_PASSWORD"):
            factory.get_vetis_client()


class TestMockClient:
    @pytest.fixture(autouse=True)
    def clean(self):
        MockVetisClient.reset()
        yield
        MockVetisClient.reset()

    def test_cache_down_falls_back_to_memory(self):
        broken = mock.Mock(get=mock.Mock(side_effect=OSError("redis")), set=mock.Mock(side_effect=OSError("redis")),
                           delete_many=mock.Mock(side_effect=OSError("redis")))
        with mock.patch("django.core.cache.cache", broken):
            assert mock_client._cache_get("x") is None
            assert mock_client._cache_set("x", 1) is False
            mock_client._cache_delete_many(["x"])

    def test_poll_reads_other_process_from_cache(self):
        client = MockVetisClient()
        app_id = client.submit(operation_code="AMS.HRT.1.RegisterAnimal", body_xml="<a/>",
                               local_transaction_id="ltx-c").application_id
        MockVetisClient._store.clear()  # «другой процесс»: в памяти заявки нет, есть в кэше
        assert client.poll(app_id).state in ("ACCEPTED", "IN_PROCESS", "COMPLETED")
        MockVetisClient._store.clear()
        assert client.submit(operation_code="X", body_xml="<a/>",
                             local_transaction_id="ltx-c").application_id == app_id

    @pytest.mark.parametrize("operation,marker", [
        ("AMS.HRT.2.RegisterAnimalIdentificationMeans", "<identifier>"),
        ("AMS.HRT.3.RegisterAnimalVeterinaryEvent", "<vetEvent>"),
        ("AMS.HRT.1.TerminateAnimalRegistration", "<result>"),
    ])
    def test_completed_payloads(self, operation, marker):
        client = MockVetisClient()
        app_id = client.submit(operation_code=operation, body_xml="<a/>", local_transaction_id=operation).application_id
        with mock.patch.object(MockVetisClient, "clock", staticmethod(lambda: 10 ** 10)):
            assert marker in client.poll(app_id).result_data_xml

    def test_scenarios_and_window(self):
        client = MockVetisClient()
        with pytest.raises(VetisValidationError):
            client.submit(operation_code="X", body_xml="<scenario_validate/>", local_transaction_id="v")
        assert client._scenario_for_operation("X", "<scenario_slow/>") == "slow"
        old = ChangeRecord("g1", "r1", "UPDATED", "2020-01-01T00:00:00Z", {})
        new = ChangeRecord("g2", "r2", "UPDATED", "2026-01-01T00:00:00Z", {})
        odd = ChangeRecord("g3", "r3", "UPDATED", "not-a-date", {})
        for record in (old, new, odd):
            MockVetisClient.inject_change("animal", record)
        since, until = datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 6, 1, tzinfo=UTC)
        assert client.get_changes(entity_type="animal", since=since, until=None) == [new, odd]
        assert client.get_changes(entity_type="animal", since=None, until=until) == [old, odd]
        assert client.healthcheck()


class TestBaseAndErrors:
    def test_base_defaults(self):
        class Minimal(VetisClient):
            def submit(self, **kw):
                return None

            def poll(self, application_id):
                return None

        client = Minimal()
        assert client.get_changes(entity_type="animal", since=None, until=None) == [] and client.healthcheck()

    def test_retryable_flags(self):
        assert VetisTransportError("x").is_retryable and VetisFault("x").is_retryable
        assert not any(cls("x").is_retryable for cls in (VetisAuthError, VetisValidationError, VetisTTLExpired))


def test_receive_fault():
    from apps.integration.transport.envelope import parse_receive_response

    xml = (b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><soap:Fault>'
           b'<faultcode>Client</faultcode><faultstring>ttl</faultstring></soap:Fault></soap:Body></soap:Envelope>')
    with pytest.raises(VetisFault):
        parse_receive_response(xml)
