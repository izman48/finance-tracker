"""The day and decimal helpers every money path shares (T-12-8).

They live outside `app.services.analytics` so that importing them runs
nothing else: the holdings engine needs them, and taking them from
`analytics.common` ran the analytics package `__init__`, which imports the
holdings modules back (a cycle that broke `import app.services.holdings.inputs`
on its own). `analytics.common` re-exports these same objects, so code and
the test clock that patch `_today` see one function.
"""
from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal

from app.core.clock import uk_today


def _today() -> date:
    """The UK day (T-11-9): every money path takes its day from here."""
    return uk_today()


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _add_months(d: date, months: int, month_day: int | None = None) -> date:
    """`d` moved by whole months; a day the month doesn't have becomes its
    last one. Count from the first date, not from the one before, or a 31st
    becomes a 28th for good after February.

    `month_day` is the day `d` was meant for, when `d` may itself have been
    cut short (28 Feb for the 31st). It is ignored unless `d` is the last day
    of its month and the day is later, so a stale one changes nothing."""
    if month_day is None or month_day <= d.day or d.day != _days_in(d.year, d.month):
        month_day = d.day
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(month_day, _days_in(year, month)))


def _days_in(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]
