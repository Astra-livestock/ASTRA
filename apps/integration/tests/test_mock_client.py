"""
Тесты in-process симулятора T2 (MockVetisClient).

Симулятор используется как production-grade dev-окружение. Покрытие:
    - submit возвращает applicationId
    - дедупликация по localTransactionId
    - poll проходит ACCEPTED → IN_PROCESS → COMPLETED по мере хода времени
      (часы симулятора подменяются — без sleep и зависимости от скорости Redis)
    - сценарий reject возвращает ошибки
    - сценарий fault бросит VetisAuthError
    - результат COMPLETED содержит сгенерированный GUID для RegisterAnimal
"""
import pytest

from apps.integration.transport.exceptions import VetisAuthError, VetisValidationError
from apps.integration.transport.mock_client import MockVetisClient


@pytest.fixture(autouse=True)
def _reset_mock():
    MockVetisClient.reset()
    yield
    MockVetisClient.reset()


@pytest.fixture
def clock(monkeypatch):
    """Управляемые часы симулятора: clock.advance(сек)."""
    class Clock:
        now = 1_000_000.0

        def advance(self, seconds):
            self.now += seconds

    c = Clock()
    monkeypatch.setattr(MockVetisClient, "clock", staticmethod(lambda: c.now))
    return c


class TestMockSubmit:
    def test_submit_returns_application_id(self):
        client = MockVetisClient()
        result = client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<x/>",
            local_transaction_id="ltx-1",
        )
        assert result.application_id

    def test_submit_dedup_by_local_transaction_id(self):
        client = MockVetisClient()
        r1 = client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<x/>", local_transaction_id="same-tx",
        )
        r2 = client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<y/>", local_transaction_id="same-tx",
        )
        assert r1.application_id == r2.application_id

    def test_fault_scenario_raises_auth_error(self):
        client = MockVetisClient()
        with pytest.raises(VetisAuthError):
            client.submit(
                operation_code="AMS.HRT.1.RegisterAnimal",
                body_xml="<scenario_fault/>",
                local_transaction_id="tx-fault",
            )

    def test_validate_scenario_raises_validation_error(self):
        client = MockVetisClient()
        with pytest.raises(VetisValidationError):
            client.submit(
                operation_code="AMS.HRT.1.RegisterAnimal",
                body_xml="<scenario_validate/>",
                local_transaction_id="tx-valid",
            )


class TestMockPoll:
    def test_unknown_application_returns_rejected(self):
        client = MockVetisClient()
        result = client.poll("does-not-exist")
        assert result.state == "REJECTED"
        assert result.is_terminal

    def test_happy_path_progresses_to_completed(self, clock):
        client = MockVetisClient()
        delay = MockVetisClient.HAPPY_DELAY_SEC
        sub = client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<x/>", local_transaction_id="tx-happy",
        )
        r1 = client.poll(sub.application_id)
        assert (r1.state, r1.is_terminal) == ("ACCEPTED", False)

        clock.advance(delay * 0.5)
        r2 = client.poll(sub.application_id)
        assert (r2.state, r2.is_terminal) == ("IN_PROCESS", False)

        clock.advance(delay)
        r3 = client.poll(sub.application_id)
        assert (r3.state, r3.is_terminal) == ("COMPLETED", True)
        assert "guid" in r3.result_data_xml
        assert "uuid" in r3.result_data_xml

    def test_reject_scenario(self, clock):
        client = MockVetisClient()
        sub = client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<scenario_reject/>",
            local_transaction_id="tx-rej",
        )
        clock.advance(MockVetisClient.HAPPY_DELAY_SEC + 1)
        result = client.poll(sub.application_id)
        assert result.state == "REJECTED"
        assert result.is_terminal
        assert result.errors


class TestMockHelpers:
    def test_reset_clears_store(self):
        client = MockVetisClient()
        client.submit(
            operation_code="AMS.HRT.1.RegisterAnimal",
            body_xml="<x/>", local_transaction_id="tx",
        )
        assert MockVetisClient.submitted_applications()
        MockVetisClient.reset()
        assert not MockVetisClient.submitted_applications()
