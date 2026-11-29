"""The balance line, and what is read off it: safe to spend, coming up,
payday and the pay cycle.

The line is the money in your current accounts, day by day: today's balance,
then each expected payment that still counts, on its date. A payment whose
date has passed and still counts sits on today.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .paid import Settled, counts, is_late
from .things import CURRENT, IN, Account, ExpectedPayment, Id, Plan

# With no salary plan there is no payday, so look this far ahead.
DAYS_WITHOUT_PAYDAY = 30


@dataclass(frozen=True)
class Point:
    date: date
    balance: Decimal
    payments: tuple[ExpectedPayment, ...] = ()


@dataclass(frozen=True)
class Warning:
    """The first day a current account, or all of them together (account
    None), is expected to go below zero."""

    account: Id | None
    date: date
    balance: Decimal


def _signed(p: ExpectedPayment) -> Decimal:
    return p.amount if p.direction == IN else -p.amount


def _on_the_line(accounts: list[Account], expected: list[ExpectedPayment], today: date, until: date):
    """The payments that move the line, each with the day it sits on."""
    current = {a.id for a in accounts if a.type == CURRENT}
    return sorted(
        ((max(p.date, today), p) for p in expected
         if counts(p, today) and p.date <= until and (p.account is None or p.account in current)),
        key=lambda pair: pair[0],
    )


def balance_line(accounts: list[Account], expected: list[ExpectedPayment], today: date, until: date) -> list[Point]:
    """A point for today, then one for each later day something is expected."""
    balance = sum((a.balance for a in accounts if a.type == CURRENT), Decimal(0))
    by_day: dict[date, list[ExpectedPayment]] = {today: []}
    for day, p in _on_the_line(accounts, expected, today, until):
        by_day.setdefault(day, []).append(p)
    points = []
    for day in sorted(by_day):
        balance += sum((_signed(p) for p in by_day[day]), Decimal(0))
        points.append(Point(day, balance, tuple(by_day[day])))
    return points


def warnings(accounts: list[Account], expected: list[ExpectedPayment], today: date, until: date) -> list[Warning]:
    """Where the money is expected to run out: all current accounts
    together, and each one on its own (the total can be fine while one
    account is short)."""
    out = []
    first = next((pt for pt in balance_line(accounts, expected, today, until) if pt.balance < 0), None)
    if first is not None:
        out.append(Warning(None, first.date, first.balance))
    for account in (a for a in accounts if a.type == CURRENT):
        own = [p for p in expected if p.account == account.id]
        first = next((pt for pt in balance_line([account], own, today, until) if pt.balance < 0), None)
        if first is not None:
            out.append(Warning(account.id, first.date, first.balance))
    return out


def next_payday(expected: list[ExpectedPayment], today: date) -> date | None:
    """The date of the next salary that has not arrived and is not late.

    None if there is no salary plan.
    """
    waiting = [
        p.date for p in expected
        if p.is_salary and p.direction == IN and p.paid_by is None and not p.skipped and not is_late(p, today)
    ]
    return min(waiting, default=None)


def safe_to_spend(accounts: list[Account], expected: list[ExpectedPayment], today: date) -> Decimal:
    """The lowest point of the line from today up to the next payday.

    Bills due on payday count; the pay itself does not, because you cannot
    know which lands first. Never below zero.
    """
    payday = next_payday(expected, today)
    until = max(payday, today) if payday else today + timedelta(days=DAYS_WITHOUT_PAYDAY)
    before_pay = [p for p in expected if not (p.is_salary and p.direction == IN and p.date == payday)]
    lowest = min(pt.balance for pt in balance_line(accounts, before_pay, today, until))
    return max(lowest, Decimal(0))


def coming_up(expected: list[ExpectedPayment], today: date, limit: int = 4) -> list[ExpectedPayment]:
    """The next few payments to show: overdue and late ones first (their
    dates are in the past), then what is still to come."""
    shown = [p for p in expected if counts(p, today) or is_late(p, today)]
    return sorted(shown, key=lambda p: p.date)[:limit]


def pay_cycle(plans: list[Plan], settled: Settled, expected: list[ExpectedPayment], today: date) -> tuple[date, date] | None:
    """From the day you were last paid to the day before you are next paid.

    The start is the day the salary arrived, if it came early; otherwise the
    day it was expected. So a salary that is late starts the cycle on its
    expected date, and the start does not move when it finally arrives. None
    if there is no salary plan or it has never been due.
    """
    salary = {p.id for p in plans if p.is_salary}
    starts = [min(when, day) for (plan, when), day in settled.paid_on.items() if plan in salary and day <= today]
    starts += [p.date for p in expected if p.is_salary and is_late(p, today)]
    if starts:
        start = max(starts)
    else:
        due = [p.date for p in expected if p.is_salary and p.date <= today]
        if not due:
            return None
        start = max(due)
    payday = next_payday(expected, today)
    if payday is None:
        return None
    return start, max(payday - timedelta(days=1), today)


__all__ = [
    "Point", "Warning", "balance_line", "coming_up", "next_payday", "pay_cycle",
    "safe_to_spend", "warnings",
]
