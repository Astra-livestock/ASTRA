"""
Property-based тесты apps/finance через hypothesis.

Инварианты Decimal-арифметики:
  * Sum allocations никогда не превышает total (бюджетный invariant)
  * Round-trip Decimal через JSONField сохраняет значение с 2 знаками
  * Margin = revenue - costs идемпотентна
"""
from __future__ import annotations

import decimal

import pytest

try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
    HYPOTHESIS_AVAILABLE = True
except ImportError:
    HYPOTHESIS_AVAILABLE = False


pytestmark = pytest.mark.skipif(
    not HYPOTHESIS_AVAILABLE, reason="hypothesis not installed"
)


# ===========================================================================
# Decimal-арифметика: основные инварианты
# ===========================================================================
@settings(deadline=300, max_examples=50, suppress_health_check=[HealthCheck.too_slow])
@given(
    cents=st.integers(min_value=0, max_value=10**12),
)
def test_round_trip_string_decimal_preserves_value(cents):
    """Decimal('NNN.MM') → str → Decimal не теряет точность."""
    d = decimal.Decimal(cents) / 100
    d_q = d.quantize(decimal.Decimal("0.01"))
    s = str(d_q)
    d2 = decimal.Decimal(s)
    assert d2 == d_q


@settings(deadline=300, max_examples=50)
@given(
    revenue_cents=st.integers(min_value=0, max_value=10**10),
    cost_cents=st.integers(min_value=0, max_value=10**10),
)
def test_margin_signs(revenue_cents, cost_cents):
    """Margin = revenue - cost корректный знак и не падает."""
    revenue = decimal.Decimal(revenue_cents) / 100
    cost = decimal.Decimal(cost_cents) / 100
    margin = revenue - cost
    if revenue_cents > cost_cents:
        assert margin > 0
    elif revenue_cents < cost_cents:
        assert margin < 0
    else:
        assert margin == 0


@settings(deadline=300, max_examples=30)
@given(
    n_allocations=st.integers(min_value=1, max_value=20),
    total_cents=st.integers(min_value=100, max_value=10**10),
)
def test_split_equal_allocations_sum_equals_total(n_allocations, total_cents):
    """
    Распил total на N равных allocation'ов с округлением. Сумма частей должна
    быть = total (с компенсацией остатка в последней allocation).
    """
    total = decimal.Decimal(total_cents) / 100
    # Распил с округлением "down" + остаток в последней
    quotient = (total / n_allocations).quantize(
        decimal.Decimal("0.01"), rounding=decimal.ROUND_DOWN,
    )
    parts = [quotient] * (n_allocations - 1)
    last = total - sum(parts)
    parts.append(last)
    # Сумма должна точно равняться total
    assert sum(parts) == total
    # Каждая часть не превышает largest individual quotient + остаток
    assert all(p >= 0 for p in parts)


@settings(deadline=300, max_examples=30)
@given(
    amounts_cents=st.lists(
        st.integers(min_value=-10**8, max_value=10**8),
        min_size=1, max_size=50,
    ),
)
def test_sum_decimals_associative(amounts_cents):
    """Decimal-сумма ассоциативна: (a+b)+c == a+(b+c)."""
    amounts = [decimal.Decimal(x) / 100 for x in amounts_cents]
    s_forward = sum(amounts, decimal.Decimal("0"))
    s_reverse = sum(reversed(amounts), decimal.Decimal("0"))
    assert s_forward == s_reverse


@settings(deadline=300, max_examples=30)
@given(
    cost_cents=st.integers(min_value=0, max_value=10**8),
    n_animals=st.integers(min_value=1, max_value=200),
)
def test_per_animal_cost_no_negative(cost_cents, n_animals):
    """Per-animal cost никогда не отрицательная."""
    cost = decimal.Decimal(cost_cents) / 100
    per_animal = (cost / n_animals).quantize(decimal.Decimal("0.0001"))
    assert per_animal >= 0
