"""Which expected payments have been paid, and by which transaction.

Money out pays the plan's latest date on or before it, if that one is still
owed, and only otherwise the next date, early. Money in does the opposite:
it pays the next date if it is early enough, and only otherwise a date that
has passed. Both lean the cautious way: a bill is never marked paid too
soon, and pay is never expected twice. A one-off can be paid only up to 30
days after its date. One transaction pays one expected payment.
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
# A one-off not seen paid stops counting this long after its date. It has no
# next payment to take over from it, so without a limit it would count for
# ever, even after it was paid in a way we could not recognise.
ONE_OFF_OVERDUE_DAYS = 30
# A payment pays a plan only if it is between half and twice the amount.
AT_LEAST, AT_MOST = Decimal("0.5"), Decimal(2)
# A plan with only a name you typed is paid by an amount this close, from a
# payee that shares a word with the name.
CLOSE_POUNDS, CLOSE_SHARE = Decimal(1), Decimal("0.02")
# Words that say nothing about who was paid.
EMPTY_WORDS = frozenset({
    "THE", "AND", "FOR", "LTD", "LIMITED", "PLC", "COM", "WWW", "PAYMENT", "PAID", "BILL", "DIRECT", "DEBIT",
    "STANDING", "ORDER", "REF", "CARD", "TRANSFER", "BANK",
})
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


def _words(text: str | None) -> list[str]:
    """The words of a name, leaving out references: banks add a different
    one to each payment ("LOAN PAYMENT 4471"), so any word with three or
    more digits in a row is ignored."""
    return [w for w in re.findall(r"[A-Z0-9]+", (text or "").upper()) if not re.search(r"\d{3,}", w)]


def same_payee(a: str | None, b: str | None) -> bool:
    """The same name once reference numbers and dates are left out."""
    return bool(_words(a)) and _words(a) == _words(b)


def shares_a_word(a: str | None, b: str | None) -> bool:
    """A word of three letters or more, other than an empty one, in both."""
    def useful(text):
        return {w for w in _words(text) if len(w) >= 3 and w not in EMPTY_WORDS}

    return bool(useful(a) & useful(b))


def could_pay(tx: Transaction, plan: Plan) -> bool:
    """Whether an unlinked transaction looks like a payment of this plan.

    Same way, and either the bank's payee and between half and twice the
    amount, or, for a plan with only a name you typed, a payee that shares a
    word with the name and an amount within £1 or 2%. The exact amount alone
    is not enough: round amounts are paid to all sorts of people.
    """
    if plan.id in tx.not_plans or tx.direction != plan.direction:
        return False
    if plan.payee is None:
        return shares_a_word(tx.payee, plan.name) and close_amount(tx.amount, plan.amount)
    return same_payee(tx.payee, plan.payee) and plan.amount * AT_LEAST <= tx.amount <= plan.amount * AT_MOST


def close_amount(paid: Decimal, expected: Decimal) -> bool:
    return abs(paid - expected) <= max(CLOSE_POUNDS, expected * CLOSE_SHARE)


def date_it_pays(plan: Plan, tx: Transaction, settled: Settled, any_date: bool = False) -> date | None:
    """The expected date this transaction pays, or None if there is none.

    For money out, the latest date on or before the transaction if it is
    still owed (a late payment pays what is late), else the next date if
    the transaction is early enough for it. For money in, the next date
    first, then the latest one passed. A one-off's date must be no more than
    30 days before the transaction. `any_date` is for a link you made by
    hand, which pays the nearest date still owed, whatever it is.
    """
    reach = HAND_LINK_DAYS if any_date else early_days(plan)
    dates = expected_dates(plan, tx.date + timedelta(days=reach))
    free = [d for d in dates if (plan.id, d) not in settled.paid and d not in plan.skipped]
    if any_date:
        return min(free, key=lambda d: (abs((d - tx.date).days), d), default=None)
    due = [d for d in dates if d <= tx.date]
    late = due[-1] if due and due[-1] in free else None
    if late is not None and plan.repeat is None and late < tx.date - timedelta(days=ONE_OFF_OVERDUE_DAYS):
        late = None
    early = next((d for d in free if d > tx.date), None)
    return (early or late) if plan.direction == IN else (late or early)


def settle(plans: list[Plan], transactions: list[Transaction]) -> Settled:
    """Link each transaction to the plan it paid, oldest transaction first.

    A transaction that already has a plan (from an earlier sync, or made by
    hand) keeps it. Otherwise it is offered to every plan it could pay and
    goes to the one whose amount is closest, then whose date is nearest.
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
        plan, when = min(choices, key=lambda c: (_gap(tx.amount, c[0].amount), abs((c[1] - tx.date).days)))
        settled.paid[(plan.id, when)] = tx.id
        settled.paid_on[(plan.id, when)] = tx.date
        settled.plan_of[tx.id] = plan.id
    return settled


def _gap(paid: Decimal, expected: Decimal) -> Decimal:
    """How far a payment is from the expected amount, as a share of it."""
    return abs(paid - expected) / expected if expected else Decimal(0)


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
            skipped=d in plan.skipped, is_salary=plan.is_salary, once=plan.repeat is None,
        )
        for d in dates[max(len(past) - 1, 0):]
    ]


def counts(p: ExpectedPayment, today: date) -> bool:
    """Whether this payment still moves your balance.

    Not if it is paid or skipped. Money out counts until it is paid, or
    until the plan's next payment takes over; a one-off, which has no next
    payment, for 30 days. Money in counts until it is late.
    """
    if p.paid_by is not None or p.skipped:
        return False
    if p.direction == IN:
        return not is_late(p, today)
    return not (p.once and p.date < today - timedelta(days=ONE_OFF_OVERDUE_DAYS))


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
