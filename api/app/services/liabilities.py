"""Liabilities: amortisation and the figures derived from it (T-10-7a).

The user enters a liability's terms; everything else (payoff date, interest
left, total cost) is computed here at read time and never stored. Money stays
Decimal throughout.

APR is the effective yearly rate UK lenders quote, so the rate per payment is
(1 + APR)^(1/n) - 1 for n payments a year (monthly: (1 + APR)^(1/12) - 1).
Each period interest is charged on the balance, rounded half-up to the penny,
then the payment is taken (the last payment clears what is left).

The start date sets the payment day. The entered balance is the balance on
the as-of date with any payment due that day already taken, so the first
scheduled payment is the first one after the as-of date, and it carries a
full period's interest.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.orm import Session

from app.models import CommitmentRule, CommitmentStatus, Liability
from app.core.basics import _add_months

# Bound on the schedule (sec, T-10-7a): a payment barely above the interest
# must give a 422, never a loop that runs for centuries. 600 months.
MAX_SCHEDULE_YEARS = 50
# Payments a year, and the step from one payment date to the next.
PERIODS_PER_YEAR = {"monthly": 12, "four_weekly": 13, "fortnightly": 26, "weekly": 52}
_WEEKS_PER_STEP = {"four_weekly": 4, "fortnightly": 2, "weekly": 1}
# An as-of balance older than this gets an "update your balance" prompt.
STALE_AFTER_DAYS = 90
PENNY = Decimal("0.01")


class PaymentTooLow(ValueError):
    """The payment never clears the balance (or not within the cap)."""

    def __init__(self, first_interest: Decimal, payment: Decimal):
        self.first_interest = first_interest
        self.payment = payment
        super().__init__(self.message)

    @property
    def message(self) -> str:
        if self.payment <= self.first_interest:
            return (
                f"A payment of £{self.payment} doesn't cover the interest of "
                f"£{self.first_interest} it would be charged. Increase the payment."
            )
        return (
            f"At £{self.payment} a payment the balance would take more than "
            f"{MAX_SCHEDULE_YEARS} years to clear. Increase the payment."
        )


@dataclass(frozen=True)
class ScheduleRow:
    due_date: date
    interest: Decimal
    payment: Decimal
    balance_after: Decimal


@dataclass(frozen=True)
class Schedule:
    rows: list[ScheduleRow]

    @property
    def payoff_date(self) -> date:
        return self.rows[-1].due_date

    @property
    def interest_remaining(self) -> Decimal:
        return sum((r.interest for r in self.rows), Decimal("0.00"))

    @property
    def total_cost(self) -> Decimal:
        return sum((r.payment for r in self.rows), Decimal("0.00"))


def period_rate(apr_pct: Decimal, cadence: str = "monthly") -> Decimal:
    """Rate per payment from an effective annual rate given in percent."""
    return (1 + apr_pct / 100) ** (Decimal(1) / PERIODS_PER_YEAR[cadence]) - 1


def payment_date(start: date, cadence: str, n: int, month_day: int | None = None) -> date:
    """The n-th payment date counting from `start` (n = 0 is `start`).
    `month_day`: the day of the month to keep, if `start` may be a date a
    short month cut."""
    if cadence == "monthly":
        return _add_months(start, n, month_day)
    return start + timedelta(weeks=_WEEKS_PER_STEP[cadence] * n)


def first_payment_after(start: date, cadence: str, balance_as_of: date) -> date:
    """The first payment date after the as-of date on the start date's cycle."""
    if start > balance_as_of:
        return start
    if cadence == "monthly":
        n = (balance_as_of.year - start.year) * 12 + balance_as_of.month - start.month
    else:
        n = (balance_as_of - start).days // (7 * _WEEKS_PER_STEP[cadence])
    while payment_date(start, cadence, n) <= balance_as_of:
        n += 1
    return payment_date(start, cadence, n)


def amortise(
    balance: Decimal, apr_pct: Decimal, payment: Decimal, first_payment: date, cadence: str = "monthly",
    month_day: int | None = None,
) -> Schedule:
    """Schedule from `balance` until it reaches zero. `month_day` is the day
    the loan is paid on (its start date's), which `first_payment` may have
    lost to a short month.

    Raises PaymentTooLow when the payment doesn't cover the first period's
    interest or the balance isn't cleared within MAX_SCHEDULE_YEARS.
    """
    rate = period_rate(apr_pct, cadence)
    first_interest = _interest(balance, rate)
    if payment <= first_interest:
        raise PaymentTooLow(first_interest, payment)

    rows: list[ScheduleRow] = []
    remaining = balance
    for n in range(MAX_SCHEDULE_YEARS * PERIODS_PER_YEAR[cadence]):
        interest = _interest(remaining, rate)
        paid = min(payment, remaining + interest)
        remaining = remaining + interest - paid
        rows.append(ScheduleRow(payment_date(first_payment, cadence, n, month_day), interest, paid, remaining))
        if remaining == 0:
            return Schedule(rows)
    raise PaymentTooLow(first_interest, payment)


def _schedule_from(liability: Liability, balance: Decimal, first_payment: date) -> Schedule:
    """The liability's schedule for `balance`, on its start date's day."""
    return amortise(
        balance, liability.apr, liability.payment or Decimal(0), first_payment, liability.cadence,
        liability.start_date.day,
    )


def _interest(balance: Decimal, rate: Decimal) -> Decimal:
    return (balance * rate).quantize(PENNY, rounding=ROUND_HALF_UP)


def next_payment_on(start: date, cadence: str, balance_as_of: date, today: date) -> date:
    """The next payment: on or after today (never a past date), and after the
    as-of date, whose balance already reflects that day's payment."""
    return first_payment_after(start, cadence, max(balance_as_of, today - timedelta(days=1)))


def is_linked(liability: Liability, confirmed_ids: set) -> bool:
    """Its repayment is a linked, confirmed commitment, so the payments are
    forecast. `confirmed_ids` is `confirmed_commitment_ids` for its user."""
    return not liability.opted_out and liability.linked_commitment_id in confirmed_ids


def confirmed_commitment_ids(db: Session, user_id) -> set:
    """Ids of the user's confirmed commitments (plaintext columns only)."""
    rows = db.query(CommitmentRule.id).filter(
        CommitmentRule.user_id == user_id, CommitmentRule.status == CommitmentStatus.CONFIRMED.value,
    )
    return {row[0] for row in rows}


def remaining_schedule(
    liability: Liability, today: date, linked: bool,
) -> tuple[Decimal, list[ScheduleRow]] | None:
    """Today's balance and the payments still to come, or None when there is
    no schedule (repaid irregularly, or a stored row that no longer clears).

    Linked (T-10-8): the schedule runs from the as-of balance and the
    payments due before today are taken as made, since they are in the
    forecast as the linked commitment. Not linked: nothing proves a payment
    was made, so today's balance is the entered one (assuming payments that
    never happened would understate the debt) and the schedule starts today.
    """
    payment = liability.payment
    if liability.opted_out or payment is None:  # no payment only when opted out
        return None
    try:
        if not linked:
            first = next_payment_on(liability.start_date, liability.cadence, liability.balance_as_of, today)
            rows = _schedule_from(liability, liability.balance, first).rows
            return liability.balance, rows
        first = first_payment_after(liability.start_date, liability.cadence, liability.balance_as_of)
        rows = _schedule_from(liability, liability.balance, first).rows
    except PaymentTooLow:
        return None
    past = [r for r in rows if r.due_date < today]
    return (past[-1].balance_after if past else liability.balance), rows[len(past):]


def current_balance(liability: Liability, today: date, linked: bool) -> Decimal:
    """Today's balance (see `remaining_schedule`), never below £0."""
    schedule = remaining_schedule(liability, today, linked)
    return liability.balance if schedule is None else schedule[0]


def derived_figures(liability: Liability, today: date, linked: bool) -> dict:
    """The read-time figures for a stored liability. The schedule figures are
    null when there is no schedule (they would be guesses)."""
    schedule = remaining_schedule(liability, today, linked)
    figures: dict = {
        "current_balance": liability.balance,
        "next_payment_date": None,
        "payments_remaining": None,
        "payoff_date": None,
        "interest_remaining": None,
        "total_cost": None,
        "paid_off": False,
        "balance_stale": (today - liability.balance_as_of).days > STALE_AFTER_DAYS,
    }
    if schedule is None:
        return figures
    balance, rows = schedule
    final = rows[-1].due_date if rows else _final_payment(liability)
    return figures | {
        "current_balance": balance,
        "next_payment_date": rows[0].due_date if rows else None,
        "payments_remaining": len(rows),
        "payoff_date": final,
        "interest_remaining": sum((r.interest for r in rows), Decimal("0.00")),
        "total_cost": sum((r.payment for r in rows), Decimal("0.00")),
        "paid_off": not rows,
    }


def _final_payment(liability: Liability) -> date:
    """The last scheduled payment of a linked liability (already paid off)."""
    first = first_payment_after(liability.start_date, liability.cadence, liability.balance_as_of)
    return _schedule_from(liability, liability.balance, first).payoff_date


def owed_on(liability: Liability, today: date, day: date, linked: bool) -> Decimal:
    """What a liability will owe on a future day. Linked: per the schedule
    (its payments are in the cashflow as the commitment). Otherwise flat at
    today's balance: nothing says a payment will leave the bank, so the debt
    isn't paid down either (overstates debt, the safe side)."""
    schedule = remaining_schedule(liability, today, linked)
    if schedule is None or not linked:
        return current_balance(liability, today, linked)
    balance, rows = schedule
    paid = [r for r in rows if r.due_date <= day]
    return paid[-1].balance_after if paid else balance


# UK early settlement: the lender may add up to 58 days' interest (T-10-11).
SETTLEMENT_INTEREST_DAYS = 58
NO_SCHEDULE = "This loan has no repayment schedule, so there is nothing to work out."
SAVINGS_NOTE = "Money kept in savings could earn interest instead. nilu shows the figures; the choice is yours."


def settlement_figure(balance: Decimal, apr_pct: Decimal) -> Decimal:
    """Today's balance plus up to 58 days' interest at the effective APR."""
    factor = (1 + apr_pct / 100) ** (Decimal(SETTLEMENT_INTEREST_DAYS) / Decimal(365))
    return (balance * factor).quantize(PENNY, rounding=ROUND_HALF_UP)


def overpayment(liability: Liability, today: date, linked: bool, lump_sum: Decimal) -> dict:
    """What a lump sum paid today does, the payment unchanged. Read-only.
    Raises ValueError (with a message for the user) when there is no
    schedule or the lump sum is above the settlement figure."""
    schedule = remaining_schedule(liability, today, linked)
    if schedule is None or not schedule[1] or liability.payment is None:
        raise ValueError(NO_SCHEDULE)
    balance, rows = schedule
    settlement = settlement_figure(balance, liability.apr)
    if lump_sum > settlement:
        raise ValueError(f"The lump sum can be at most the settlement figure, £{settlement}.")
    left = balance - lump_sum
    after = _schedule_from(liability, left, rows[0].due_date).rows if left > 0 else []
    interest_before = sum((r.interest for r in rows), Decimal("0.00"))
    # Clearing the loan today: anything above the balance is the settlement
    # interest, paid rather than saved (eng-a on #191).
    interest_after = sum((r.interest for r in after), Decimal("0.00")) if left > 0 else -left
    return {
        "lump_sum": lump_sum,
        "settlement_figure": settlement,
        "settlement_interest": settlement - balance,
        "payments_before": len(rows),
        "payments_after": len(after),
        "payments_saved": len(rows) - len(after),
        "interest_before": interest_before,
        "interest_after": interest_after,
        "interest_saved": interest_before - interest_after,
        "payoff_date_before": rows[-1].due_date,
        "payoff_date_after": after[-1].due_date if after else None,
        "note": SAVINGS_NOTE,
    }


def mortgages_owed_by_property(db: Session, user_id, today: date) -> dict:
    """{property asset id: what its mortgages owe today} (T-12-6b), each at
    the same balance net worth counts. For the equity line only."""
    confirmed = confirmed_commitment_ids(db, user_id)
    owed: dict = {}
    mortgages = db.query(Liability).filter(
        Liability.user_id == user_id, Liability.kind == "mortgage", Liability.property_asset_id.isnot(None),
    )
    for m in mortgages:
        owed[m.property_asset_id] = owed.get(m.property_asset_id, Decimal(0)) + current_balance(
            m, today, is_linked(m, confirmed))
    return owed
