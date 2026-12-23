"""Skipping a card's next repayment, e.g. when it was paid early.

Only the shown payment is skipped. What the card still owes moves to the next
pay day, so a skip never hides a debt. Synthetic fixture: £2,000 owed.
"""
from datetime import timedelta
from decimal import Decimal

import pytest

from app.models import AccountSetting, CommitmentRule, RepaymentScheduleItem
from app.services import analytics_service as svc
from app.services.analytics import repayments
from app.services.analytics.common import _add_months
from tests.clock import TODAY
from tests.unit.test_statement_balance_strategy import DUE, NEXT_DUE, World

PAY_DAY = TODAY + timedelta(days=5)


def _setting(w) -> AccountSetting:
    return w.db.query(AccountSetting).filter(AccountSetting.account_id == w.card.id).one()


def _skip(w):
    return svc.skip_next_repayment(w.db, w.user, w.card)


def _on_day(monkeypatch, day):
    monkeypatch.setattr(repayments, "_today", lambda: day)


def test_a_fixed_payment_is_skipped_once_and_the_rest_carry_on(db_session):
    w = World(db_session, "fixed", "monthly", "2000", repayment_day=1, repayment_fixed_amount=Decimal("300"))
    before = w.repayments()
    assert _skip(w) == before[0][0]
    assert w.repayments() == before[1:]


def test_a_full_balance_moves_to_the_next_pay_day(db_session):
    w = World(db_session, "full_balance", "end_of_month", "2000")
    ((first, owed),) = w.repayments(days=31)[:1]
    _skip(w)
    ((later, still_owed),) = w.repayments()
    assert later > first
    assert still_owed == owed == Decimal("2000")


def test_skipping_again_skips_the_following_payment(db_session):
    w = World(db_session, "fixed", "monthly", "2000", repayment_day=1, repayment_fixed_amount=Decimal("300"))
    before = w.repayments()
    _skip(w)
    assert _skip(w) == before[1][0]
    assert w.repayments() == before[2:]


def test_the_forecast_and_safe_to_spend_leave_out_the_skipped_payment(db_session):
    w = World(db_session, "fixed", "monthly", "2000", repayment_day=PAY_DAY.day, repayment_fixed_amount=Decimal("300"))
    db_session.add(CommitmentRule(
        user_id=w.user.id, direction="income", label="Pay", amount=Decimal("1000"), cadence="monthly",
        next_date=TODAY + timedelta(days=15), source="manual", status="confirmed", is_payday=True,
    ))
    db_session.commit()
    forecast, safe = w.forecast_repayments(), svc.get_summary(db_session, w.user)["safe_to_spend"]
    _skip(w)
    assert w.forecast_repayments() == forecast[1:]
    assert svc.get_summary(db_session, w.user)["safe_to_spend"] == safe + Decimal("300")


def test_a_skipped_statement_is_not_asked_for_again(db_session):
    w = World(db_session)
    w.statement()
    assert w.repayments() == [(DUE, Decimal("5000")), (NEXT_DUE, Decimal("1000"))]
    assert _skip(w) == DUE
    # Until the payment syncs the card still owes it all: overstated, never hidden.
    assert w.repayments() == [(NEXT_DUE, Decimal("6000"))]


def test_a_new_statement_after_a_skip_is_due_as_usual(db_session):
    w = World(db_session)
    w.statement()
    _skip(w)
    w.statement(balance="700", statement_date=TODAY, due=TODAY + timedelta(days=25))
    _setting(w).repayment_skipped_through = TODAY - timedelta(days=1)
    db_session.commit()
    assert w.repayments()[0] == (TODAY + timedelta(days=25), Decimal("700"))


@pytest.mark.parametrize("cadence, step", [
    ("weekly", lambda d: d + timedelta(days=7)),
    ("every_n_months", lambda d: _add_months(d, 3)),
])
def test_with_no_first_payment_date_the_skip_holds_the_next_day(db_session, monkeypatch, cadence, step):
    w = World(db_session, "full_balance", cadence, "2000")
    assert _skip(w) == TODAY
    tomorrow = TODAY + timedelta(days=1)
    _on_day(monkeypatch, tomorrow)
    events = svc.repayment_events(db_session, w.user, tomorrow, tomorrow + timedelta(days=120))
    assert events[0]["due_date"] == step(TODAY)


def test_card_due_date_with_no_statement_holds_the_next_day(db_session, monkeypatch):
    w = World(db_session, balance="2000")
    skipped = _skip(w)
    assert skipped == TODAY + timedelta(days=30)
    tomorrow = TODAY + timedelta(days=1)
    _on_day(monkeypatch, tomorrow)
    events = svc.repayment_events(db_session, w.user, tomorrow, tomorrow + timedelta(days=120))
    assert events[0]["due_date"] == _add_months(skipped, 1)


def test_a_scheduled_payment_is_skipped_on_its_own(db_session):
    w = World(db_session, "scheduled", None, "2000", instalment_card=True)
    for days in (5, 35):
        db_session.add(RepaymentScheduleItem(
            user_id=w.user.id, account_id=w.card.id, due_date=TODAY + timedelta(days=days), amount=Decimal("100"),
        ))
    db_session.commit()
    _skip(w)
    assert w.repayments() == [(TODAY + timedelta(days=35), Decimal("100"))]


def test_a_bill_tied_to_the_card_does_not_bring_the_skipped_payment_back(db_session):
    """The larger of a card's repayment and its linked bill counts, so the
    bill's own date for the skipped payment must go too."""
    w = World(db_session, "fixed", "monthly", "2000", repayment_day=PAY_DAY.day, repayment_fixed_amount=Decimal("300"))
    bill = CommitmentRule(
        user_id=w.user.id, direction="expense", label="Card DD", amount=Decimal("400"), cadence="monthly",
        next_date=PAY_DAY, source="manual", status="confirmed", card_account_id=w.card.id, card_link_source="user",
    )
    db_session.add(bill)
    db_session.commit()
    _skip(w)
    occurrences, reps = repayments.scheduled_outflows(db_session, w.user, [bill], TODAY, PAY_DAY)
    assert (occurrences, reps) == ([], [])


def test_nothing_to_skip_on_a_card_that_owes_nothing(db_session):
    w = World(db_session, "full_balance", "end_of_month", "0")
    assert _skip(w) is None
    assert _setting(w).repayment_skipped_through is None
