"""Planned items: payment plans, one-offs, and manual recurring movements."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.models import CommitmentDirection, PlannedItem

from .cadence import _step
from .common import _d


def installment_amount(total, installments: int, apr=None, fee=None) -> Decimal:
    """Per-installment payment. Even split by default; simple interest + fee if set."""
    n = installments or 1
    base = _d(total)
    if fee:
        base += _d(fee)
    if apr:
        # Simple interest over the plan term (installments assumed ~monthly).
        base += _d(total) * (_d(apr) / Decimal(100)) * (Decimal(n) / Decimal(12))
    return (base / Decimal(n)).quantize(Decimal("0.01"))


def planned_events(item: PlannedItem, start: date, end: date) -> list[tuple]:
    """(date, signed_amount) movements for a planned item within [start, end]."""
    sign = Decimal(1) if item.direction == CommitmentDirection.INCOME.value else Decimal(-1)
    out: list[tuple] = []

    if item.kind == "one_off":
        if start <= item.start_date <= end:
            out.append((item.start_date, sign * _d(item.amount)))
        return out

    if item.kind == "installment_plan":
        per = installment_amount(item.total_amount, item.installments or 1, item.apr, item.fee_amount)
        for n in range(item.installments or 0):
            d = _nth_payment(item, n)
            if start <= d <= end:
                out.append((d, sign * per))
        return out

    # recurring
    n = 0
    while (d := _nth_payment(item, n)) <= end and n < 600:
        if d >= start and (item.end_date is None or d <= item.end_date):
            out.append((d, sign * _d(item.amount)))
        n += 1
    return out


def _nth_payment(item: PlannedItem, n: int) -> date:
    """Always counted from the start date, so the 31st stays the 31st."""
    return _step(item.start_date, item.cadence or "monthly", item.interval_days, item.interval_months, n)


def planned_expense_occurrences(planned: list, states: dict, start, end) -> list[tuple]:
    """(item, date, amount > 0) for each planned expense due in [start, end],
    (a one-off already paid is left out; one overdue and unpaid is still due)."""
    out = []
    for item in planned:
        if item.direction == "income":
            continue
        state = states.get(item.id)
        if state is None:  # recurring / payment plan: by schedule
            out.extend((item, d, -a) for d, a in planned_events(item, start, end) if a < 0)
        elif state.counted and max(item.start_date, start) <= end:
            out.append((item, max(item.start_date, start), _d(item.amount)))
    return out
