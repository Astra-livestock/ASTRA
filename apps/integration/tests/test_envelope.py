"""
Тесты сборки/парсинга SOAP-конвертов ВетИС.

Проверяем:
    - submit-конверт содержит все обязательные элементы AMS;
    - receive-конверт корректно ссылается на applicationId;
    - parse_submit_response достаёт applicationId;
    - parse_receive_response распознаёт ACCEPTED/IN_PROCESS/COMPLETED/REJECTED;
    - SOAP Fault конвертируется в VetisFault.
"""
import pytest
from lxml import etree

from apps.integration.transport.envelope import (
    build_receive_envelope,
    build_submit_envelope,
    parse_receive_response,
    parse_submit_response,
)
from apps.integration.transport.exceptions import VetisFault
from apps.integration.transport.wsse import build_username_token


def _token():
    return build_username_token("user", "pass")


class TestBuildSubmitEnvelope:
    def test_envelope_well_formed(self):
        env = build_submit_envelope(
            token=_token(),
            api_key="K-1", issuer_id="I-1", service_id="hrt-svc",
            local_transaction_id="ltx-1",
            body_xml='<animal><name>Бурёнка</name></animal>',
        )
        # Должен распарситься без ошибок
        root = etree.fromstring(env)
        assert root.tag.endswith("Envelope")

    def test_contains_required_elements(self):
        env = build_submit_envelope(
            token=_token(),
            api_key="MY-API-KEY",
            issuer_id="MY-ISSUER",
            service_id="hrt-svc",
            local_transaction_id="abc-123",
            body_xml="<x/>",
        )
        env_str = env.decode("utf-8")
        assert "MY-API-KEY" in env_str
        assert "MY-ISSUER" in env_str
        assert "abc-123" in env_str
        assert "submitApplicationRequest" in env_str
        assert "<wsse:Security" in env_str

    def test_body_xml_embedded_verbatim(self):
        body = '<RegisterAnimal><id>42</id></RegisterAnimal>'
        env = build_submit_envelope(
            token=_token(),
            api_key="K", issuer_id="I", service_id="s",
            local_transaction_id="t", body_xml=body,
        )
        assert body in env.decode("utf-8")


class TestBuildReceiveEnvelope:
    def test_contains_application_id(self):
        env = build_receive_envelope(
            token=_token(),
            api_key="K", issuer_id="I",
            application_id="APP-XYZ-9",
        )
        s = env.decode("utf-8")
        assert "APP-XYZ-9" in s
        assert "receiveApplicationResultRequest" in s


class TestParseSubmitResponse:
    def test_extracts_application_id(self):
        xml = b'''<?xml version="1.0"?>
        <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
          <soap:Body>
            <ns:submitApplicationResponse xmlns:ns="http://api.vetrf.ru/schema/cdm/application">
              <ns:applicationId>APP-12345</ns:applicationId>
            </ns:submitApplicationResponse>
          </soap:Body>
        </soap:Envelope>'''
        result = parse_submit_response(xml)
        assert result["application_id"] == "APP-12345"

    def test_soap_fault_raises(self):
        xml = b'''<?xml version="1.0"?>
        <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
          <soap:Body>
            <soap:Fault>
              <faultcode>Server</faultcode>
              <faultstring>internal error</faultstring>
            </soap:Fault>
          </soap:Body>
        </soap:Envelope>'''
        with pytest.raises(VetisFault) as ei:
            parse_submit_response(xml)
        assert ei.value.fault_code == "Server"

    def test_missing_application_id_raises(self):
        xml = b'<?xml version="1.0"?><x/>'
        with pytest.raises(VetisFault):
            parse_submit_response(xml)


class TestParseReceiveResponse:
    def _wrap(self, status: str, extra: str = "") -> bytes:
        return f'''<?xml version="1.0"?>
        <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
          <soap:Body>
            <ns:receiveApplicationResultResponse xmlns:ns="http://api.vetrf.ru/schema/cdm/application">
              <ns:applicationStatus>{status}</ns:applicationStatus>
              {extra}
            </ns:receiveApplicationResultResponse>
          </soap:Body>
        </soap:Envelope>'''.encode("utf-8")

    def test_accepted(self):
        result = parse_receive_response(self._wrap("ACCEPTED"))
        assert result["state"] == "ACCEPTED"
        assert result["errors"] == []

    def test_in_process(self):
        result = parse_receive_response(self._wrap("IN_PROCESS"))
        assert result["state"] == "IN_PROCESS"

    def test_completed_with_data(self):
        extra = '<ns:applicationResult><ns:data><animal><guid>G-1</guid></animal></ns:data></ns:applicationResult>'
        result = parse_receive_response(self._wrap("COMPLETED", extra))
        assert result["state"] == "COMPLETED"
        assert "G-1" in result["result_data_xml"]

    def test_rejected_with_errors(self):
        extra = '<ns:errors><ns:error>УНСМ занят</ns:error><ns:error>Поле X пусто</ns:error></ns:errors>'
        result = parse_receive_response(self._wrap("REJECTED", extra))
        assert result["state"] == "REJECTED"
        assert "УНСМ занят" in result["errors"]
        assert "Поле X пусто" in result["errors"]
