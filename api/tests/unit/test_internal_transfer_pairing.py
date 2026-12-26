"""detect_internal_transfers pairs exactly what comparing every pair would,
without comparing every pair."""
import random
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models import TransactionType
from app.services.analytics.common import detect_internal_transfers

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def every_pair(txns: list) -> set:
    """The rule spelled out, as it ran until it was indexed: every
    transaction against every later one less than three days after it."""
    excluded: set = set()
    ordered = sorted(txns, key=lambda t: t.transaction_date)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            if (b.transaction_date - a.transaction_date).days > 2:
                break
            if a.account_id == b.account_id:
                continue
            if abs(Decimal(str(a.amount or 0)) - Decimal(str(b.amount or 0))) > Decimal("0.01"):
                continue
            if {a.transaction_type, b.transaction_type} == {"debit", "credit"}:
                excluded.add(a.id)
                excluded.add(b.id)
    return excluded


def tx(id, kind, amount, when=START, account="a"):
    return SimpleNamespace(
        id=id, transaction_type=kind, amount=amount, transaction_date=when, account_id=account,
    )


AMOUNTS = {
    "whole pence": [Decimal(a) for a in ("10", "10.00", "10.01", "10.02", "9.99", "55.5", "0", "-10", "-10.01")],
    "parts of a penny": [
        Decimal(a) for a in ("10", "10.005", "10.0049", "10.01", "10.0149", "10.015", "10.0151", "-0.005", "0.005", "-0.0051")
    ],
    "other types": [10, 10.01, "10.02", None, 0, Decimal("0.01"), -10.0],
}
ZONES = [timezone.utc, timezone(timedelta(hours=1)), timezone(timedelta(hours=-11)), timezone(timedelta(hours=14))]
TYPES = ["debit", "credit", TransactionType.DEBIT, TransactionType.CREDIT]


@pytest.mark.parametrize("amounts", list(AMOUNTS))
@pytest.mark.parametrize("aware", [True, False], ids=["mixed offsets", "naive"])
def test_same_answer_as_comparing_every_pair(amounts, aware):
    r = random.Random(f"{amounts} {aware}")
    paired = 0
    for _ in range(400):
        accounts = [uuid.UUID(int=i) for i in range(r.randint(1, 4))]
        span = r.choice([1, 4, 15])
        txns = []
        for i in range(r.randint(0, 40)):
            # The odd second lands gaps just under, on and just over 3 days.
            when = START + timedelta(days=r.randrange(span), seconds=r.choice([0, 0, 1, 43_200, 86_399]))
            when = when.astimezone(r.choice(ZONES)) if aware else when.replace(tzinfo=None)
            txns.append(tx(i, r.choice(TYPES), r.choice(AMOUNTS[amounts]), when, r.choice(accounts)))
        expected = every_pair(txns)
        assert detect_internal_transfers(txns) == expected
        paired += len(expected)
    assert paired > 1000  # the ledgers do exercise pairing


@pytest.mark.parametrize("gap, pairs", [
    (timedelta(days=3) - timedelta(microseconds=1), True),
    (timedelta(days=3), False),
])
@pytest.mark.parametrize("first, second", [("debit", "credit"), ("credit", "debit")])
def test_less_than_three_days_apart_either_way_round(gap, pairs, first, second):
    legs = [tx(1, first, Decimal("50")), tx(2, second, Decimal("50"), START + gap, "b")]
    assert detect_internal_transfers(legs) == ({1, 2} if pairs else set())


@pytest.mark.parametrize("credit, pairs", [("50.01", True), ("49.99", True), ("50.0101", False), ("49.9899", False)])
def test_a_penny_apart_still_pairs(credit, pairs):
    legs = [tx(1, "debit", Decimal("50")), tx(2, "credit", Decimal(credit), account="b")]
    assert detect_internal_transfers(legs) == ({1, 2} if pairs else set())


def test_nothing_to_pair():
    assert detect_internal_transfers([]) == set()
    assert detect_internal_transfers([tx(1, "debit", Decimal("5"))]) == set()


@pytest.mark.parametrize("accounts", [1, 2])
def test_work_grows_with_the_ledger_not_its_square(accounts):
    """Thousands of equal amounts in one three-day window. One account is the
    worst case: nothing pairs, so no search can stop early."""
    count = 0

    class Id:
        def __init__(self, n):
            self.n = n

        def __eq__(self, other):
            nonlocal count
            count += 1
            return self.n == other.n

    class When(datetime):
        def __sub__(self, other):
            nonlocal count
            count += 1
            return super().__sub__(other)

    txns = [
        tx(i, "debit" if i % 2 else "credit", Decimal("10"),
           When(2026, 1, 1 + i % 3, tzinfo=timezone.utc), Id(i % 4 // 2 % accounts))
        for i in range(2000)
    ]
    found = detect_internal_transfers(txns)
    assert len(found) == (0 if accounts == 1 else 2000)
    assert count < 10 * len(txns)
