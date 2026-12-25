"""Payments on the 29th to 31st keep their day after a shorter month.

A date is always counted from the day the payment is set for, never from the
(perhaps shortened) date before it. The stored `next_date` moves on as time
passes, so `CommitmentRule.month_day` remembers the day a short month hid.
"""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models import CommitmentRule, PlannedItem
from app.services import budget_pace, plan
from app.services import liabilities as loans
from app.services.analytics import commitments
from app.services.analytics.cadence import commitment_occurrences, occurrences_between
from app.services.analytics.late_income import last_expected
from app.services.analytics.planned import planned_events
from app.services.analytics.repayments import next_repayment_date
from app.services.claude_keep import _expense_held, _version
from tests.unit.test_analytics_service import _user

JAN_31, FEB_28, MAR_31 = date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)


def _bill(next_date, *, month_day=None, cadence="monthly", interval_months=None, **extra):
    fields = dict(direction="expense", label="Bill", amount=Decimal("10"), cadence=cadence, interval_days=None,
                  interval_months=interval_months, next_date=next_date, month_day=month_day, ends_on=None)
    return SimpleNamespace(**(fields | extra))


def _stored(db, next_date, **extra):
    user = _user(db)
    fields = dict(direction="expense", label="Bill", amount=Decimal("10"), cadence="monthly", status="confirmed")
    rule = CommitmentRule(user_id=user.id, next_date=next_date, **(fields | extra))
    db.add(rule)
    db.commit()
    return user, rule


@pytest.mark.parametrize("first, expected", [
    (JAN_31, [JAN_31, FEB_28, MAR_31, date(2027, 4, 30), date(2027, 5, 31)]),
    (date(2027, 1, 30), [date(2027, 1, 30), FEB_28, date(2027, 3, 30), date(2027, 4, 30), date(2027, 5, 30)]),
    (date(2027, 1, 29), [date(2027, 1, 29), FEB_28, date(2027, 3, 29), date(2027, 4, 29), date(2027, 5, 29)]),
    (date(2027, 1, 28), [date(2027, 1, 28), FEB_28, date(2027, 3, 28), date(2027, 4, 28), date(2027, 5, 28)]),
])
def test_a_monthly_bill_returns_to_its_day_after_february(first, expected):
    assert commitment_occurrences(_bill(first), first, date(2027, 5, 31)) == expected


def test_a_leap_february_keeps_the_29th():
    dates = commitment_occurrences(_bill(date(2028, 1, 31)), date(2028, 2, 1), date(2028, 3, 31))
    assert dates == [date(2028, 2, 29), date(2028, 3, 31)]


def test_every_three_months_returns_to_the_31st():
    bill = _bill(date(2026, 8, 31), cadence="every_n_months", interval_months=3)
    assert commitment_occurrences(bill, date(2026, 9, 1), date(2027, 8, 31)) == [
        date(2026, 11, 30), FEB_28, date(2027, 5, 31), date(2027, 8, 31)]


def test_a_stored_february_date_remembers_the_31st_in_both_directions():
    bill = _bill(FEB_28, month_day=31)
    assert commitment_occurrences(bill, FEB_28, MAR_31) == [FEB_28, MAR_31]
    assert occurrences_between(bill, JAN_31, MAR_31) == [JAN_31, FEB_28, MAR_31]


def test_a_remembered_day_the_date_does_not_match_is_ignored():
    """The day only explains a date a short month cut; any other date stands
    on its own (a version held back from Claude, or an edit)."""
    assert commitment_occurrences(_bill(date(2027, 2, 15), month_day=31), FEB_28, MAR_31) == [date(2027, 3, 15)]


def test_a_final_payment_in_the_end_month_still_counts():
    """A loan's bill saved before this fix ends on its drifted final date."""
    bill = _bill(MAR_31, ends_on=date(2027, 5, 28))
    assert commitment_occurrences(bill, MAR_31, date(2027, 12, 31)) == [MAR_31, date(2027, 4, 30), date(2027, 5, 31)]


@pytest.mark.parametrize("due_dates", [plan._due, budget_pace._due_so_far])
def test_dates_worked_back_from_the_next_one_keep_the_day(due_dates):
    assert due_dates(_bill(date(2027, 4, 30), month_day=31), JAN_31, MAR_31) == [JAN_31, FEB_28, MAR_31]
    assert due_dates(_bill(date(2027, 5, 31)), JAN_31, MAR_31) == [JAN_31, FEB_28, MAR_31]


@pytest.mark.parametrize("next_date", [JAN_31, date(2027, 5, 31)])
def test_pay_expected_on_the_31st_is_not_expected_on_the_28th(next_date):
    assert last_expected(_bill(next_date, direction="income"), date(2027, 4, 2)) == MAR_31


def test_the_last_payday_keeps_its_day(db_session):
    user, _ = _stored(db_session, date(2027, 5, 31), direction="income")
    assert commitments.last_payday(db_session, user, date(2027, 4, 2)) == MAR_31


def test_moving_a_stale_date_on_remembers_the_day(db_session, monkeypatch):
    user, rule = _stored(db_session, JAN_31)
    seen = []
    for today in (date(2027, 2, 1), date(2027, 3, 1), date(2027, 4, 1), date(2027, 5, 1)):
        monkeypatch.setattr(commitments, "_today", lambda today=today: today)
        commitments.sync_suggestions(db_session, user)
        db_session.refresh(rule)
        seen.append(rule.next_date)
    assert seen == [FEB_28, MAR_31, date(2027, 4, 30), date(2027, 5, 31)]


def test_skipping_february_lands_on_31_march(db_session):
    user, rule = _stored(db_session, JAN_31)
    dates = [commitments.skip_commitment(db_session, user, rule.id).next_date for _ in range(3)]
    assert dates == [FEB_28, MAR_31, date(2027, 4, 30)]


def test_choosing_a_date_forgets_the_old_day(db_session):
    _, rule = _stored(db_session, JAN_31)
    rule.move_to(FEB_28, 31)
    rule.next_date = FEB_28  # saving the form with the date untouched
    assert rule.month_day == 31
    rule.next_date = date(2027, 4, 30)
    assert rule.month_day is None


def test_a_bill_saved_without_a_remembered_day_is_not_guessed(db_session):
    """Nothing says a stored 28 March was once the 31st, so it stays."""
    user, rule = _stored(db_session, date(2027, 3, 28))
    assert commitments.skip_commitment(db_session, user, rule.id).next_date == date(2027, 4, 28)
    assert rule.month_day is None


def test_versions_held_back_from_claude_keep_the_day():
    link = dict(id=1, account_id=None, status="confirmed", card_account_id=None, card_link_source=None)
    rule = _bill(FEB_28, month_day=31, **link)
    before = _bill(FEB_28, **(link | {"amount": Decimal("20")}))
    del before.month_day  # an audit entry never recorded it
    held = _expense_held(rule, before, lambda v: v.amount)
    for version in (held, _version(rule, before)):
        assert commitment_occurrences(version, MAR_31 - timedelta(days=10), MAR_31) == [MAR_31]


@pytest.mark.parametrize("kind", ["recurring", "installment_plan"])
def test_planned_payments_keep_their_day(kind):
    item = PlannedItem(kind=kind, direction="expense", name="Sofa", amount=Decimal("10"), total_amount=Decimal("40"),
                       installments=4, start_date=JAN_31, cadence="monthly")
    assert [d for d, _ in planned_events(item, JAN_31, date(2027, 4, 30))] == [
        JAN_31, FEB_28, MAR_31, date(2027, 4, 30)]


def test_a_card_paid_every_three_months_keeps_its_day():
    card = SimpleNamespace(repayment_cadence="every_n_months", repayment_interval_months=3,
                           repayment_anchor_date=date(2026, 8, 31))
    assert next_repayment_date(card, date(2027, 3, 1)) == date(2027, 5, 31)


def _loan():
    return SimpleNamespace(balance=Decimal("1000.00"), apr=Decimal("0"), payment=Decimal("100.00"),
                           start_date=date(2026, 8, 31), cadence="monthly", balance_as_of=date(2027, 2, 1),
                           opted_out=False)


@pytest.mark.parametrize("linked", [True, False])
def test_a_loans_schedule_keeps_the_start_dates_day(linked):
    _, rows = loans.remaining_schedule(_loan(), date(2027, 2, 10), linked)
    assert [r.due_date for r in rows[:3]] == [FEB_28, MAR_31, date(2027, 4, 30)]


def test_a_loan_payment_is_not_taken_as_made_before_its_day():
    """On 30 March the 31 March payment is still owed."""
    assert loans.remaining_schedule(_loan(), date(2027, 3, 30), True)[0] == Decimal("900.00")


def test_an_overpaid_loan_ends_on_the_loans_day():
    figures = loans.overpayment(_loan(), date(2027, 2, 10), True, Decimal("100.00"))
    assert (figures["payoff_date_before"], figures["payoff_date_after"]) == (date(2027, 11, 30), date(2027, 10, 31))


@pytest.mark.parametrize("cadence, interval_days", [("weekly", None), ("custom_days", 28)])
def test_a_bill_counted_in_days_has_no_day_of_the_month(db_session, cadence, interval_days):
    user, rule = _stored(db_session, JAN_31, cadence=cadence, interval_days=interval_days)
    commitments.skip_commitment(db_session, user, rule.id)
    assert rule.month_day is None
