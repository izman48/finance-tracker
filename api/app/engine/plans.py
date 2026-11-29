"""A plan lists its expected payments: one date and one amount each."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from .things import Plan

PENNY = Decimal("0.01")


def add_months(d: date, months: int) -> date:
    """The same day `months` later, or the last day of a shorter month."""
    index = d.month - 1 + months
    year, month = d.year + index // 12, index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def nth_date(plan: Plan, n: int) -> date:
    """The date of payment number n (the first is 0).

    Always counted from the first date, never from the payment before, so a
    plan on the 31st comes back to the 31st after a short month.
    """
    if plan.repeat is None:
        return plan.first_date
    if plan.repeat.unit == "months":
        return add_months(plan.first_date, n * plan.repeat.every)
    return plan.first_date + timedelta(days=n * plan.repeat.every)


def how_many(plan: Plan) -> int | None:
    """How many payments the plan has; None if it runs until stopped."""
    return 1 if plan.repeat is None else plan.times


def expected_dates(plan: Plan, until: date) -> list[date]:
    """Every date the plan expects a payment, up to and including `until`."""
    dates: list[date] = []
    count = how_many(plan)
    n = 0
    while count is None or n < count:
        d = nth_date(plan, n)
        if d > until or (plan.end_date is not None and d > plan.end_date):
            break
        dates.append(d)
        n += 1
    return dates


def amount_on(plan: Plan, when: date) -> Decimal:
    """What the payment on `when` is.

    Instalments are equal, rounded down to the penny, and the last one takes
    the rest: 100 in 3 is 33.33, 33.33, 33.34.
    """
    if plan.total is None or not plan.times:
        return plan.amount
    each = (plan.total / plan.times).quantize(PENNY, rounding=ROUND_DOWN)
    if when == nth_date(plan, plan.times - 1):
        return plan.total - each * (plan.times - 1)
    return each
