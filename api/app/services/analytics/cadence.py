"""Cadence math: stepping dates forward/back and expanding commitment occurrences."""
from __future__ import annotations

from datetime import date, timedelta

from app.models import CommitmentCadence, CommitmentRule

from .common import _add_months


def _cadence_from_interval(avg_days: float) -> tuple[str, int | None, int | None]:
    """Map an average gap in days to (cadence, interval_days, interval_months)."""
    if avg_days <= 10:
        return CommitmentCadence.WEEKLY.value, None, None
    if 25 <= avg_days <= 35:
        return CommitmentCadence.MONTHLY.value, None, None
    if 80 <= avg_days <= 100:
        return CommitmentCadence.EVERY_N_MONTHS.value, None, 3
    if 170 <= avg_days <= 195:
        return CommitmentCadence.EVERY_N_MONTHS.value, None, 6
    return CommitmentCadence.CUSTOM_DAYS.value, max(1, round(avg_days)), None


def _every(cadence: str, interval_days: int | None, interval_months: int | None) -> tuple[int, int]:
    """How far apart payments are, as (months, days); one of them is 0."""
    if cadence == CommitmentCadence.WEEKLY.value:
        return 0, 7
    if cadence == CommitmentCadence.MONTHLY.value:
        return 1, 0
    if cadence == CommitmentCadence.EVERY_N_MONTHS.value:
        return interval_months or 1, 0
    return 0, interval_days or 30


def _step(
    d: date, cadence: str, interval_days: int | None, interval_months: int | None,
    n: int = 1, month_day: int | None = None,
) -> date:
    """The date `n` payments after `d` (before it, if negative).

    To list several dates, raise `n` from one fixed date. Never step from the
    previous result: a 31st cut to 28 February would stay on the 28th.
    """
    months, days = _every(cadence, interval_days, interval_months)
    return _add_months(d, n * months, month_day) if months else d + timedelta(days=n * days)


def nth_date(rule, n: int) -> date:
    """The rule's date `n` payments after its `next_date` (before it, if
    negative), on the day it is set for. Held-back copies of a rule and test
    doubles may not carry a `month_day`; then `next_date` is that day."""
    return _step(
        rule.next_date, rule.cadence, rule.interval_days, rule.interval_months, n, getattr(rule, "month_day", None),
    )


def index_on_or_after(rule, day: date) -> int:
    """The smallest `n` whose `nth_date` is on or after `day`."""
    months, days = _every(rule.cadence, rule.interval_days, rule.interval_months)
    # At most one payment early, whatever the day of the month.
    n = (
        (day.year - rule.next_date.year) * 12 + day.month - rule.next_date.month - 1
    ) // months if months else (day - rule.next_date).days // days
    while nth_date(rule, n) < day:
        n += 1
    return n


def occurrences_between(rule, start: date, end: date) -> list[date]:
    """Every date on the rule's cycle within [start, end] (inclusive), those
    before its `next_date` included, never after its `ends_on`."""
    return _dates_from(rule, index_on_or_after(rule, start), end)


def commitment_occurrences(rule: CommitmentRule, start: date, end: date) -> list[date]:
    """Dates on which a commitment still falls within [start, end]
    (inclusive): from its `next_date`, never after its `ends_on`."""
    return _dates_from(rule, max(0, index_on_or_after(rule, start)), end)


def _dates_from(rule, n: int, end: date) -> list[date]:
    out: list[date] = []
    while (d := nth_date(rule, n)) <= end and not _ended(rule, d):
        out.append(d)
        n += 1
    return out


def _ended(rule, d: date) -> bool:
    """`d` is after the rule's last payment. `ends_on` is that payment's own
    date, so a payment later in the same month is still that one: a loan's
    bill saved before dates kept their day ends on the 28th for a 31st."""
    ends_on = getattr(rule, "ends_on", None)
    if ends_on is None or d <= ends_on:
        return False
    months, _ = _every(rule.cadence, rule.interval_days, rule.interval_months)
    return not months or (d.year, d.month) != (ends_on.year, ends_on.month)
