"""
Сборка и парсинг SOAP-конвертов ВетИС.

Конверт ВетИС.API имеет фиксированную структуру:

    <soapenv:Envelope xmlns:soapenv="..." xmlns:vetis="..." xmlns:apldef="...">
      <soapenv:Header>
        <wsse:Security ...>UsernameToken</wsse:Security>
      </soapenv:Header>
      <soapenv:Body>
        <vetis:submitApplicationRequest>
          <vetis:apiKey>{apiKey}</vetis:apiKey>
          <vetis:issuerId>{issuerId}</vetis:issuerId>
          <vetis:issueDate>2026-04-16T10:00:00.000Z</vetis:issueDate>
          <vetis:serviceId>{serviceId}</vetis:serviceId>
          <vetis:localTransactionId>{uuid}</vetis:localTransactionId>
          <vetis:application>
            <vetis:data>
              <!-- Конкретный body операции, напр. RegisterAnimalRequest -->
            </vetis:data>
          </vetis:application>
        </vetis:submitApplicationRequest>
      </soapenv:Body>
    </soapenv:Envelope>

Используем lxml для гарантированно валидного XML и быстрого парсинга
через XPath с namespace-map.
"""
from __future__ import annotations

from datetime import UTC, datetime

from django.utils.translation import gettext
from lxml import etree

from .wsse import UsernameToken

SOAPENV_NS = "http://schemas.xmlsoap.org/soap/envelope/"
APLDEF_NS = "http://api.vetrf.ru/schema/cdm/application"
APL_NS = "http://api.vetrf.ru/schema/cdm/application"
DT_NS = "http://api.vetrf.ru/schema/cdm/dictionary/v2"
BASE_NS = "http://api.vetrf.ru/schema/cdm/base"

NSMAP = {
    "soapenv": SOAPENV_NS,
    "apldef": APLDEF_NS,
    "apl": APL_NS,
    "dt": DT_NS,
    "base": BASE_NS,
}


def _utc_iso() -> str:
    """ISO-8601 UTC с миллисекундной точностью, как требует ВетИС."""
    now = datetime.now(tz=UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def build_submit_envelope(
    *,
    token: UsernameToken,
    api_key: str,
    issuer_id: str,
    service_id: str,
    local_transaction_id: str,
    body_xml: str,
) -> bytes:
    """
    Собрать конверт submitApplicationRequest для AMS.

    body_xml — готовая XML-строка с конкретной операцией Хорриот, например:
        '<merc:RegisterAnimalRequest xmlns:merc="...">...</merc:RegisterAnimalRequest>'
    """
    envelope = (
        f'<soapenv:Envelope xmlns:soapenv="{SOAPENV_NS}" '
        f'xmlns:apldef="{APLDEF_NS}" xmlns:apl="{APL_NS}">'
        f'<soapenv:Header>{token.xml}</soapenv:Header>'
        f'<soapenv:Body>'
        f'<apldef:submitApplicationRequest>'
        f'<apldef:apiKey>{api_key}</apldef:apiKey>'
        f'<apldef:issuerId>{issuer_id}</apldef:issuerId>'
        f'<apldef:issueDate>{_utc_iso()}</apldef:issueDate>'
        f'<apldef:serviceId>{service_id}</apldef:serviceId>'
        f'<apldef:localTransactionId>{local_transaction_id}</apldef:localTransactionId>'
        f'<apldef:application><apldef:data>{body_xml}</apldef:data></apldef:application>'
        f'</apldef:submitApplicationRequest>'
        f'</soapenv:Body>'
        f'</soapenv:Envelope>'
    )
    return envelope.encode("utf-8")


def build_receive_envelope(
    *,
    token: UsernameToken,
    api_key: str,
    issuer_id: str,
    application_id: str,
) -> bytes:
    """Конверт receiveApplicationResultRequest для polling-фазы."""
    envelope = (
        f'<soapenv:Envelope xmlns:soapenv="{SOAPENV_NS}" '
        f'xmlns:apldef="{APLDEF_NS}">'
        f'<soapenv:Header>{token.xml}</soapenv:Header>'
        f'<soapenv:Body>'
        f'<apldef:receiveApplicationResultRequest>'
        f'<apldef:apiKey>{api_key}</apldef:apiKey>'
        f'<apldef:issuerId>{issuer_id}</apldef:issuerId>'
        f'<apldef:issueDate>{_utc_iso()}</apldef:issueDate>'
        f'<apldef:applicationId>{application_id}</apldef:applicationId>'
        f'</apldef:receiveApplicationResultRequest>'
        f'</soapenv:Body>'
        f'</soapenv:Envelope>'
    )
    return envelope.encode("utf-8")


# Ответы ВетИС разбираются парсером без внешних сущностей и сети (XXE,
# «billion laughs»): защита задана явно, а не умолчаниями lxml (.full-review D-M10)
SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False)


def safe_fromstring(xml_bytes: bytes):
    return etree.fromstring(xml_bytes, parser=SAFE_PARSER)


def _parse_xml(xml_bytes: bytes):
    """Ответ не XML (HTML-страница прокси, обрыв) — транспортная ошибка, а не падение задачи (M9)."""
    from .exceptions import VetisTransportError

    try:
        return safe_fromstring(xml_bytes)
    except etree.XMLSyntaxError as exc:
        snippet = (xml_bytes or b"")[:200].decode("utf-8", errors="replace")
        raise VetisTransportError(gettext('Ответ ВетИС не является XML: {exc}; начало ответа: {snippet!r}').format(exc=exc, snippet=snippet)) from exc


def parse_submit_response(xml_bytes: bytes) -> dict:
    """
    Распарсить ответ submitApplicationRequest.

    Возвращает {"application_id": "...", "raw": "..."} либо бросает VetisFault.
    """
    from .exceptions import VetisFault

    root = _parse_xml(xml_bytes)
    fault = _extract_fault(root)
    if fault is not None:
        raise VetisFault(
            f"SOAP Fault: {fault['code']} — {fault['string']}",
            fault_code=fault["code"],
            fault_string=fault["string"],
        )

    # //*[local-name()='applicationId']  — tolerant к namespace-различиям WSDL-версий
    app_id_nodes = root.xpath("//*[local-name()='applicationId']")
    if not app_id_nodes or not app_id_nodes[0].text:
        raise VetisFault(
            gettext("submitApplicationResponse не содержит applicationId"),
            details={"xml": xml_bytes.decode("utf-8", errors="replace")[:1000]},
        )

    return {
        "application_id": app_id_nodes[0].text.strip(),
        "raw": xml_bytes.decode("utf-8", errors="replace"),
    }


def parse_receive_response(xml_bytes: bytes) -> dict:
    """
    Распарсить ответ receiveApplicationResultRequest.

    Возможные значения applicationStatus:
        ACCEPTED   — заявка ещё не взята в обработку
        IN_PROCESS — обрабатывается
        COMPLETED  — успех, есть данные
        REJECTED   — отказ, есть errors

    Возвращает {"state": str, "result_data": dict, "errors": list, "raw": str}.
    """
    from .exceptions import VetisFault

    root = _parse_xml(xml_bytes)
    fault = _extract_fault(root)
    if fault is not None:
        raise VetisFault(
            f"SOAP Fault: {fault['code']} — {fault['string']}",
            fault_code=fault["code"],
            fault_string=fault["string"],
        )

    status_nodes = root.xpath("//*[local-name()='applicationStatus']")
    if not status_nodes or not status_nodes[0].text:
        # раньше — «UNKNOWN» и 3 дня бесполезного опроса до EXPIRED (M9)
        raise VetisFault(
            gettext("receiveApplicationResultResponse не содержит applicationStatus"),
            details={"xml": xml_bytes.decode("utf-8", errors="replace")[:1000]},
        )
    state = status_nodes[0].text.strip()

    # Текстовые ошибки внутри <errors><error>...</error></errors>
    error_nodes = root.xpath("//*[local-name()='error']")
    errors = [n.text.strip() for n in error_nodes if n.text]

    # data — payload результата (при COMPLETED). Сохраняем как сырой XML.
    data_nodes = root.xpath(
        "//*[local-name()='applicationResult']//*[local-name()='data']"
    )
    result_xml = (
        etree.tostring(data_nodes[0], encoding="unicode") if data_nodes else ""
    )

    return {
        "state": state,
        "errors": errors,
        "result_data_xml": result_xml,
        "raw": xml_bytes.decode("utf-8", errors="replace"),
    }


def _extract_fault(root) -> dict | None:
    """Извлечь SOAP Fault, если присутствует."""
    fault_nodes = root.xpath("//*[local-name()='Fault']")
    if not fault_nodes:
        return None
    fault = fault_nodes[0]
    code_nodes = fault.xpath(".//*[local-name()='faultcode' or local-name()='Code']")
    string_nodes = fault.xpath(".//*[local-name()='faultstring' or local-name()='Reason']")
    return {
        "code": code_nodes[0].text.strip() if code_nodes and code_nodes[0].text else "",
        "string": string_nodes[0].text.strip() if string_nodes and string_nodes[0].text else "",
    }
