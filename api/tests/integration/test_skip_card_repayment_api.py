"""POST /analytics/accounts/{id}/repayments/skip: Skip on a card's row in
Commitments. Ownership is covered in test_account_ownership.py."""
import pytest

from app.models import AccountSetting
from tests.integration.test_linked_commitment_guards import API, World
from tests.integration.test_oauth import _bearer


@pytest.fixture
def world(client, db_session):
    return World(client, db_session, email="skip-card@example.com")


def _skip(world, card, token=None):
    return world.client.post(f"{API}/analytics/accounts/{card}/repayments/skip", headers=_bearer(token or world.web))


def _settings(world, card, **body):
    res = world.client.patch(f"{API}/analytics/accounts/{card}/settings", json=body, headers=_bearer(world.web))
    assert res.status_code == 200, res.text


def test_skip_moves_the_card_to_its_next_payment(world):
    card = world.amex_card()
    before = world.summary()["next_repayments"][0]["due_date"]
    res = _skip(world, card)
    assert (res.status_code, res.json()) == (200, {"skipped_due_date": before})
    assert world.summary()["next_repayments"][0]["due_date"] > before


def test_a_card_with_nothing_due_is_404(world):
    assert _skip(world, world.amex_card(owed="0")).status_code == 404


def test_claude_cannot_skip_a_card_payment(world):
    card = world.amex_card()
    before = world.summary()["next_repayments"]
    assert _skip(world, card, token=world.mcp).status_code in (401, 403)
    assert world.summary()["next_repayments"] == before


def test_a_new_repayment_schedule_clears_the_skip_but_other_edits_keep_it(world):
    card = world.amex_card()
    stored = lambda: world.db.query(AccountSetting.repayment_skipped_through).filter(  # noqa: E731
        AccountSetting.account_id == card).scalar()
    _skip(world, card)
    _settings(world, card, card_apr="20", repayment_strategy="full_balance")
    assert stored() is not None
    _settings(world, card, repayment_day=1, repayment_cadence="end_of_month")
    assert stored() is None
