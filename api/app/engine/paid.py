"""Which expected payments have been paid, and by which transaction.

A transaction pays the expected payment nearest its date. It may arrive
early, by up to half the gap between payments, or late, until the plan's
next payment falls due. One transaction pays one expected payment.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from .plans import amount_on, expected_dates
from .things import (
    CARD_REPAYMENT, IN, OUT, TRANSFER, Account, ExpectedPayment, Id, Plan, Transaction,
)

# A one-off has no gap between payments, so it gets a fixed number of days.
ONE_OFF_EARLY_DAYS = 7
# A hand-made link may be for any date; look this far ahead for one.
HAND_LINK_DAYS = 366


@dataclass
class Settled:
    """The result of matching transactions to plans."""

    paid: dict[tuple[Id, date], Id] = field(default_factory=dict)  # (plan, date) -> transaction
    plan_of: dict[Id, Id] = field(default_factory=dict)  # transaction -> plan
    paid_on: dict[tuple[Id, date], date] = field(default_factory=dict)  # (plan, date) -> day it arrived


def early_days(plan: Plan) -> int:
    """How early a payment can arrive and still be this plan's."""
    if plan.repeat is None:
        return ONE_OFF_EARLY_DAYS
    gap = plan.repeat.every * (30 if plan.repeat.unit == "months" else 1)
    return gap // 2


def same_payee(a: str, b: str) -> bool:
    """The same name once reference numbers and dates are left out.

    Banks add a different reference to each payment ("LOAN PAYMENT 4471"),
    so any word with three or more digits in a row is ignored.
    """
    def words(text: str) -> list[str]:
        return [w for w in re.findall(r"[A-Z0-9]+", (text or "").upper()) if not re.search(r"\d{3,}", w)]

    return bool(words(a)) and words(a) == words(b)


def could_pay(tx: Transaction, plan: Plan) -> bool:
    """Whether an unlinked transaction looks like a payment of this plan:
    same payee, same way, and at least half the expected amount."""
    return (
        plan.id not in tx.not_plans
        and tx.direction == plan.direction
        and same_payee(tx.payee, plan.payee)
        and tx.amount * 2 >= plan.amount
    )


def date_it_pays(plan: Plan, tx: Transaction, settled: Settled, any_date: bool = False) -> date | None:
    """The expected date this transaction pays, or None if there is none.

    The nearest one not yet paid: either the latest date on or before the
    transaction, or a later date it is early for. `any_date` is for a link
    you made by hand, which may be for any date.
    """
    reach = HAND_LINK_DAYS if any_date else early_days(plan)
    dates = expected_dates(plan, tx.date + timedelta(days=reach))
    free = [d for d in dates if (plan.id, d) not in settled.paid and d not in plan.skipped]
    if not any_date:
        due = [d for d in dates if d <= tx.date]
        free = [d for d in free if d > tx.date or d == due[-1]]
    return min(free, key=lambda d: (abs((d - tx.date).days), d), default=None)


def settle(plans: list[Plan], transactions: list[Transaction]) -> Settled:
    """Link each transaction to the plan it paid, oldest transaction first.

    A transaction that already has a plan (from an earlier sync, or made by
    hand) keeps it. Otherwise it is offered to every plan it could pay and
    goes to the one whose expected date is nearest.
    """
    settled = Settled()
    by_id = {p.id: p for p in plans}
    for tx in sorted(transactions, key=lambda t: (t.date, str(t.id))):
        if tx.kind_by_hand and tx.kind in (TRANSFER, CARD_REPAYMENT):
            continue  # you said this only moved your own money
        if tx.plan is not None:
            plan = by_id.get(tx.plan)
            if plan is None:
                continue
            settled.plan_of[tx.id] = plan.id
            choices = [(plan, date_it_pays(plan, tx, settled, any_date=tx.plan_by_hand))]
        else:
            choices = [(p, date_it_pays(p, tx, settled)) for p in plans if could_pay(tx, p)]
        choices = [(p, d) for p, d in choices if d is not None]
        if not choices:
            continue
        plan, when = min(choices, key=lambda c: abs((c[1] - tx.date).days))
        settled.paid[(plan.id, when)] = tx.id
        settled.paid_on[(plan.id, when)] = tx.date
        settled.plan_of[tx.id] = plan.id
    return settled


def plan_payments(plan: Plan, settled: Settled, today: date, until: date) -> list[ExpectedPayment]:
    """The plan's expected payments that still matter: the latest one on or
    before today, and every later one up to `until`.

    Older ones are left out. If the last one was never paid it is still owed
    (or late); anything before that has been overtaken by it, so an unpaid
    bill counts for one round and a cancelled subscription does not count
    for ever.
    """
    dates = expected_dates(plan, until)
    past = [d for d in dates if d <= today]
    return [
        ExpectedPayment(
            name=plan.name, direction=plan.direction, amount=amount_on(plan, d), date=d,
            account=plan.account, plan=plan.id, paid_by=settled.paid.get((plan.id, d)),
            skipped=d in plan.skipped, is_salary=plan.is_salary,
        )
        for d in dates[max(len(past) - 1, 0):]
    ]


def counts(p: ExpectedPayment, today: date) -> bool:
    """Whether this payment still moves your balance.

    Not if it is paid or skipped. Money out counts until it is paid, however
    late. Money in counts until it is late.
    """
    if p.paid_by is not None or p.skipped:
        return False
    return p.direction == OUT or not is_late(p, today)


def is_overdue(p: ExpectedPayment, today: date) -> bool:
    """Money out whose date has passed and has not been seen paid."""
    return p.direction == OUT and p.paid_by is None and not p.skipped and p.date < today


def is_late(p: ExpectedPayment, today: date) -> bool:
    """Money in whose date has passed and has not arrived. It stops
    counting at once: money that is not here cannot be spent."""
    return p.direction == IN and p.paid_by is None and not p.skipped and p.date < today


def card_payments(
    accounts: list[Account], plans: list[Plan], settled: Settled, today: date, until: date,
) -> list[ExpectedPayment]:
    """What each card expects you to pay, worked out from what it owes now.

    Because it comes from the balance, a card repayment is never overdue: if
    it was not paid, the card still owes it and it is expected again. Money
    being paid off through instalments is left out, so it is not asked for
    twice.
    """
    out: list[ExpectedPayment] = []
    for card in accounts:
        if card.repayment is None:
            continue
        in_instalments = sum(
            (p.amount for plan in plans if plan.card == card.id and plan.times
             for p in plan_payments(plan, settled, today, date.max)
             if p.paid_by is None and not p.skipped),
            Decimal(0),
        )
        owed = card.balance - in_instalments
        when = _next_day_of_month(card.repayment.day, today)
        while owed > 0 and when <= until:
            amount = owed if card.repayment.amount is None else min(card.repayment.amount, owed)
            if amount <= 0:
                break
            out.append(ExpectedPayment(
                name=f"{card.name} repayment", direction=OUT, amount=amount, date=when,
                account=card.repayment.from_account,
            ))
            owed -= amount
            when = _next_day_of_month(card.repayment.day, when + timedelta(days=1))
    return out


def _next_day_of_month(day: int, on_or_after: date) -> date:
    def in_month(year: int, month: int) -> date:
        return date(year, month, min(day, calendar.monthrange(year, month)[1]))

    this = in_month(on_or_after.year, on_or_after.month)
    if this >= on_or_after:
        return this
    year, month = (on_or_after.year + 1, 1) if on_or_after.month == 12 else (on_or_after.year, on_or_after.month + 1)
    return in_month(year, month)


def expected(
    accounts: list[Account], plans: list[Plan], transactions: list[Transaction], today: date, until: date,
) -> list[ExpectedPayment]:
    """Every expected payment that still matters, in date order."""
    settled = settle(plans, transactions)
    payments = [p for plan in plans for p in plan_payments(plan, settled, today, until)]
    payments += card_payments(accounts, plans, settled, today, until)
    return sorted(payments, key=lambda p: (p.date, p.name))
