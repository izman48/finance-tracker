"""A sync asks the database per account, not per transaction (10WH).

It ran one SELECT per fetched transaction to find duplicates, and one reload
per new row to apply the rules, so a first connect with thousands of
transactions ran tens of thousands of statements. The ids are now checked in
batches and the rules run before the rows are saved.
"""
import asyncio
import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import event

from app.core import user_crypto
from app.models import Account, BankConnection, CategoryRule, Transaction, User
from app.services import categorization
from app.services import truelayer as truelayer_module
from app.services.truelayer import truelayer_service
from tests.integration.test_sync_per_account import _connection_with_card, _last_synced

REAL_CLIENT = httpx.AsyncClient


def _tx(tx_id, description="SHOP"):
    return {"transaction_id": tx_id, "transaction_type": "DEBIT", "amount": -12.5, "currency": "GBP",
            "description": description, "timestamp": "2026-10-10T10:00:00Z"}


def _bank(monkeypatch, current, card):
    """Each argument is the account's transactions, or an exception to raise."""

    def handler(request):
        path = request.url.path
        for wanted, answer in (("/accounts/cur-1/transactions", current), ("/cards/card-1/transactions", card)):
            if path.endswith(wanted):
                if isinstance(answer, BaseException):
                    raise answer
                return httpx.Response(200, json={"results": answer})
        return httpx.Response(404)

    monkeypatch.setattr(truelayer_module.httpx, "AsyncClient",
                        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(handler), **k))


@pytest.fixture
def bank(client, db_session):
    """A connected bank (current account and card) with one rule, SHOP -> Groceries."""
    conn_id, dek = _connection_with_card(client, db_session)
    ctx = user_crypto.current_dek.set(dek)
    conn = db_session.get(BankConnection, conn_id)
    db_session.add(CategoryRule(user_id=conn.user_id, pattern="shop", match_type="contains", match_field="any",
                                category="Groceries", counts_as="spending", source="manual"))
    db_session.commit()
    yield conn_id, dek
    user_crypto.current_dek.reset(ctx)


def _sync(db_session, conn_id):
    return asyncio.run(truelayer_service.sync_transactions(db_session.get(BankConnection, conn_id), db_session, days=88))


def _stored(db_session):
    db_session.rollback()  # only what was committed counts
    rows = db_session.query(Transaction.external_id, Transaction.category, Transaction.counts_as_override).all()
    assert len({r[0] for r in rows}) == len(rows)
    return {r[0]: (r[1], r[2]) for r in rows}


RULED = ("Groceries", "spending")


def _statements(db_session, work):
    """SQL statements `work` runs, an executemany counted once per row."""
    count = 0

    def capture(conn, cursor, statement, parameters, context, executemany):
        nonlocal count
        count += len(parameters) if executemany and statement.startswith("UPDATE") else 1

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        work()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return count


def test_the_statement_count_does_not_grow_with_the_transactions(bank, db_session, monkeypatch):
    conn_id, _ = bank
    counts = []
    for batch, size in (("a", 5), ("b", 300)):
        _bank(monkeypatch, [_tx(f"{batch}-cur-{i}") for i in range(size)], [_tx(f"{batch}-card-{i}") for i in range(size)])
        counts.append(_statements(db_session, lambda: _sync(db_session, conn_id)))
        counts.append(_statements(db_session, lambda: _sync(db_session, conn_id)))  # again, nothing new
    first_small, repeat_small, first_big, repeat_big = counts
    assert first_big <= first_small + 4 and repeat_big <= repeat_small + 2, counts
    assert first_big < 40, counts
    stored = _stored(db_session)
    assert len(stored) == 610 and set(stored.values()) == {RULED}


def test_a_long_id_list_is_checked_in_chunks(bank, db_session, monkeypatch):
    conn_id, _ = bank
    monkeypatch.setattr(truelayer_module, "ID_CHUNK", 3)
    _bank(monkeypatch, [_tx(f"t{i}") for i in range(0, 10, 2)], [])
    assert _sync(db_session, conn_id) == 5
    _bank(monkeypatch, [_tx(f"t{i}") for i in range(10)], [])
    assert _sync(db_session, conn_id) == 5
    assert len(_stored(db_session)) == 10


def test_a_repeated_id_is_stored_once(bank, db_session, monkeypatch):
    """Twice in one answer, and again from another account: the first one wins."""
    conn_id, _ = bank
    _bank(monkeypatch, [_tx("t1"), _tx("t2"), _tx("t1", "LATER")], [_tx("t2", "CARD"), _tx("t3")])
    assert _sync(db_session, conn_id) == 3
    assert set(_stored(db_session)) == {"t1", "t2", "t3"}
    descriptions = {t.external_id: t.description for t in db_session.query(Transaction)}
    assert descriptions == {"t1": "SHOP", "t2": "SHOP", "t3": "SHOP"}


def test_an_id_another_user_holds_is_skipped_without_reading_their_row(bank, db_session, monkeypatch):
    conn_id, dek = bank
    other = User(email=f"{uuid.uuid4().hex}@example.com", hashed_password="x")
    db_session.add(other)
    db_session.flush()
    ctx = user_crypto.current_dek.set(user_crypto.generate_dek())
    conn = BankConnection(user_id=other.id, provider_id="ob-x", provider_name="X")
    db_session.add(conn)
    db_session.flush()
    account = Account(user_id=other.id, bank_connection_id=conn.id, external_id="theirs", provider_name="X", account_type="TRANSACTION",
                      display_name="X", current_balance=Decimal("0"))
    db_session.add(account)
    db_session.flush()
    db_session.add(Transaction(account_id=account.id, external_id="t1", transaction_type="debit", amount=Decimal(1),
                               description="THEIRS", transaction_date=truelayer_module._utcnow()))
    db_session.commit()
    user_crypto.current_dek.reset(ctx)
    db_session.expunge_all()
    _bank(monkeypatch, [_tx("t1"), _tx("t2")], [])
    assert _sync(db_session, conn_id) == 1  # their row can't be decrypted here: loading it would raise
    assert _stored(db_session) == {"t1": (None, None), "t2": RULED}


def test_a_rules_error_does_not_stop_the_rows_from_saving(bank, db_session, monkeypatch):
    """As before: every account's rows are kept, uncategorised by the rules,
    and the sync still reports the error and isn't stamped as done."""
    conn_id, dek = bank
    _bank(monkeypatch, [_tx("t1"), _tx("t2")], [_tx("t3")])
    real = categorization.apply_rules

    def fails_after_the_first(db, user_id, transactions):
        real(db, user_id, transactions[:1])
        raise RuntimeError("rules broke")

    monkeypatch.setattr(categorization, "apply_rules", fails_after_the_first)
    with pytest.raises(RuntimeError, match="rules broke"):
        _sync(db_session, conn_id)
    assert _stored(db_session) == {"t1": (None, None), "t2": (None, None), "t3": (None, None)}
    assert _last_synced(db_session, conn_id, dek) is None


@pytest.mark.parametrize("failure", [httpx.ReadError("dropped"), httpx.ReadTimeout("")], ids=["dropped", "slow"])
def test_a_connection_lost_part_way_keeps_the_first_account(bank, db_session, monkeypatch, failure):
    conn_id, dek = bank
    _bank(monkeypatch, [_tx("t1")], failure)
    assert _sync(db_session, conn_id) == 1
    assert _stored(db_session) == {"t1": RULED}
    assert _last_synced(db_session, conn_id, dek) is not None
    _bank(monkeypatch, [_tx("t1")], [_tx("t2")])  # the next sync picks up the rest
    assert _sync(db_session, conn_id) == 1
    assert _stored(db_session) == {"t1": RULED, "t2": RULED}


def test_a_sync_stopped_part_way_leaves_saved_rows_with_their_rules(bank, db_session, monkeypatch):
    """Rules used to run after the last account, so a sync that died before
    then left its saved rows without them, and no later sync went back."""
    conn_id, _ = bank
    _bank(monkeypatch, [_tx("t1")], asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        _sync(db_session, conn_id)
    assert _stored(db_session) == {"t1": RULED}
