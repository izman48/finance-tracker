"""Disconnecting a bank deletes exactly that bank's rows, without reading them.

The database's ON DELETE rules do the work, so SQLite enforces foreign keys
here (`fk_on`, asserted), as Postgres does. Every table is compared row by
row: what belonged to the bank is gone, what pointed at it from elsewhere is
kept with the pointer cleared, and everything else, another user's rows
included, is byte for byte the same. Synthetic data only.
"""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from app.core import user_crypto
from app.core.database import Base
from app.models import (
    Account, AccountSetting, Asset, BankConnection, CardPlan, CardStatement, CommitmentLink, CommitmentRule,
    PlannedItem, RepaymentMark, RepaymentScheduleItem, Transaction,
)
from tests.integration.test_delete_account import Revokes, _mock_truelayer, fk_on  # noqa: F401
from tests.integration.test_reset_purge import BYSTANDER, VICTIM, _bearer, _dek, _seed_everything, _signup, _user

API = "/api/v1"
NOW = datetime(2026, 10, 1, tzinfo=timezone.utc)
# Everything owned by a bank, through its accounts and transactions.
BANK_TABLES = {"bank_connections", "accounts", "transactions", "account_settings", "card_statements",
               "repayment_schedule_items", "repayment_marks"}


def _add_bank(db, user_id, name, n_tx=3):
    """A bank with two accounts and a row in every table below them."""
    conn = BankConnection(user_id=user_id, provider_id=f"ob-{name}", provider_name=name,
                          access_token=f"access-{name}", refresh_token=f"refresh-{name}")
    db.add(conn)
    db.flush()
    accounts = [Account(user_id=user_id, bank_connection_id=conn.id, external_id=f"{name}-{i}-{uuid.uuid4()}",
                        provider_name=name, account_type=kind, display_name=kind, current_balance=Decimal("5"))
                for i, kind in enumerate(("TRANSACTION", "CREDIT_CARD"))]
    db.add_all(accounts)
    db.flush()
    txs = [Transaction(account_id=a.id, external_id=f"tx-{uuid.uuid4()}", transaction_type="debit",
                       amount=Decimal("9.99"), description="COFFEE", transaction_date=NOW)
           for a in accounts for _ in range(n_tx)]
    db.add_all(txs)
    db.flush()
    for a in accounts:
        db.add_all([
            AccountSetting(user_id=user_id, account_id=a.id),
            RepaymentScheduleItem(user_id=user_id, account_id=a.id, due_date=date(2026, 11, 1), amount=Decimal("20")),
            CardStatement(user_id=user_id, account_id=a.id, statement_date=date(2026, 10, 3),
                          due_date=date(2026, 10, 31), statement_balance=Decimal("50"), minimum_due=Decimal("5")),
        ])
    db.add(RepaymentMark(user_id=user_id, credit_transaction_id=txs[0].id, spend_transaction_id=txs[1].id,
                             amount=Decimal("5"), label="Sam", created_via="web"))
    db.flush()
    return conn, accounts, txs


def _snapshot(db) -> dict[str, dict]:
    """Every row of every table as stored: {table: {primary key: row}}."""
    db.expire_all()
    out = {}
    for t in Base.metadata.sorted_tables:
        raw = db.connection().exec_driver_sql(f'SELECT * FROM "{t.name}"').mappings()
        out[t.name] = {tuple(r[c.name] for c in t.primary_key.columns): dict(r) for r in raw}
    return out


@pytest.fixture
def world(client, db_session, monkeypatch, fk_on):  # noqa: F811
    """Two users, each with data everywhere. The victim has three banks: the
    seed's, Gone and Kept, with rows of each pointing at the other."""
    tokens = {}
    for email in (VICTIM, BYSTANDER):
        tokens[email] = _signup(client, email)
        _seed_everything(db_session, _user(db_session, email).id, _dek(tokens[email]))
    revokes = Revokes()
    _mock_truelayer(monkeypatch, revokes)
    ids = {}
    ctx = user_crypto.current_dek.set(_dek(tokens[VICTIM]))
    try:
        user_id = _user(db_session, VICTIM).id
        gone, (cur, card), gone_tx = _add_bank(db_session, user_id, "Gone")
        kept, (kept_cur, kept_card), kept_tx = _add_bank(db_session, user_id, "Kept")
        setting = db_session.query(AccountSetting).filter(AccountSetting.account_id == kept_card.id).one()
        setting.pay_from_account_id = cur.id
        asset = Asset(user_id=user_id, name="Pension", asset_type="pension")
        rule = CommitmentRule(user_id=user_id, direction="expense", label="Rent", amount=Decimal("950"),
                              cadence="monthly", next_date=date(2026, 11, 1), source="manual", status="confirmed",
                              account_id=cur.id, card_account_id=card.id)
        plan = CardPlan(user_id=user_id, card_account_id=card.id, name="Plan", balance=Decimal("600"),
                        instalment=Decimal("100"), fee=Decimal("2"), instalments_remaining=6, next_date=date(2026, 11, 1))
        planned = PlannedItem(user_id=user_id, name="Trip", kind="one_off", start_date=date(2026, 12, 1),
                              amount=Decimal("60"), account_id=cur.id, source_transaction_id=gone_tx[0].id)
        # Money in at the kept bank, for a spend at the bank that goes.
        mark = RepaymentMark(user_id=user_id, credit_transaction_id=kept_tx[2].id, spend_transaction_id=gone_tx[2].id,
                             amount=Decimal("5"), label="Sam", created_via="web")
        db_session.add_all([asset, rule, plan, planned, mark])
        db_session.flush()
        link = CommitmentLink(user_id=user_id, commitment_id=rule.id, asset_id=asset.id,
                              role="contribution", created_on=date(2026, 10, 1))
        db_session.add(link)
        db_session.commit()
        ids = {"gone": gone.id, "kept": kept.id, "accounts": {cur.id.hex, card.id.hex},
               "txs": {t.id.hex for t in gone_tx}, "mark": mark.id.hex, "victim": user_id.hex,
               "cleared": {("account_settings", setting.id.hex): {"pay_from_account_id"},
                           ("commitment_rules", rule.id.hex): {"account_id", "card_account_id"},
                           ("card_plans", plan.id.hex): {"card_account_id"},
                           ("planned_items", planned.id.hex): {"account_id", "source_transaction_id"}},
               "link": link.id.hex}
    finally:
        user_crypto.current_dek.reset(ctx)
    db_session.expunge_all()
    return {"tokens": tokens, "revokes": revokes, **ids}


def _changes(before, after):
    """(removed keys per table, {(table, key): changed columns}); nothing may be added."""
    removed, changed = {}, {}
    for table, rows in before.items():
        assert set(after[table]) <= set(rows), table
        if gone := set(rows) - set(after[table]):
            removed[table] = {k[0] for k in gone}
        for key, row in after[table].items():
            if cols := {c for c in row if row[c] != rows[key][c]}:
                assert all(row[c] is None for c in cols), (table, cols)
                changed[(table, key[0])] = cols
    return removed, changed


def test_disconnecting_one_bank_removes_exactly_its_rows(client, db_session, world):
    before = _snapshot(db_session)
    res = client.delete(f"{API}/banking/connections/{world['gone']}", headers=_bearer(world["tokens"][VICTIM]))
    assert (res.status_code, res.json()) == (200, {"success": True, "message": "Disconnected Gone successfully."})
    after = _snapshot(db_session)

    removed, changed = _changes(before, after)
    assert removed.keys() == BANK_TABLES
    assert removed["bank_connections"] == {world["gone"].hex}
    assert removed["accounts"] == world["accounts"]
    assert removed["transactions"] == world["txs"]
    for table in ("account_settings", "card_statements", "repayment_schedule_items"):
        assert removed[table] == {k[0] for k, r in before[table].items() if r["account_id"] in world["accounts"]}
        assert len(removed[table]) == 2
    assert len(removed["repayment_marks"]) == 2 and world["mark"] in removed["repayment_marks"]
    assert changed == world["cleared"]
    assert (world["link"],) in after["commitment_links"]
    assert db_session.connection().exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []


def test_disconnecting_every_bank_leaves_the_other_user_alone(client, db_session, world):
    before = _snapshot(db_session)
    res = client.post(f"{API}/banking/disconnect", headers=_bearer(world["tokens"][VICTIM]))
    assert (res.status_code, res.json()["message"]) == (
        200, "Disconnected 3 bank(s). All accounts and transactions have been removed.")
    after = _snapshot(db_session)

    removed, changed = _changes(before, after)
    assert removed.keys() == BANK_TABLES
    for table in BANK_TABLES:
        assert len(after[table]) == 1, table  # the bystander's one seeded row
    for table in BANK_TABLES - {"transactions"}:
        assert all(r["user_id"] != world["victim"] for r in after[table].values()), table
    assert {t for t, _ in changed} == {"commitment_rules", "card_plans", "planned_items"}
    for table, key in changed:
        assert after[table][(key,)]["user_id"] == world["victim"]
    assert db_session.connection().exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("whose", ["someone else's", "nobody's"])
def test_a_foreign_or_unknown_connection_is_404_and_touches_nothing(client, db_session, world, whose):
    before = _snapshot(db_session)
    target = world["gone"] if whose == "someone else's" else uuid.uuid4()
    res = client.delete(f"{API}/banking/connections/{target}", headers=_bearer(world["tokens"][BYSTANDER]))
    assert res.status_code == 404
    assert _snapshot(db_session) == before
    assert world["revokes"].deleted == []


def test_disconnecting_with_no_bank_is_fine(client, db_session, world):
    headers = _bearer(world["tokens"][VICTIM])
    assert client.post(f"{API}/banking/disconnect", headers=headers).status_code == 200
    before = _snapshot(db_session)
    res = client.post(f"{API}/banking/disconnect", headers=headers)
    assert (res.status_code, res.json()["message"].split(".")[0]) == (200, "Disconnected 0 bank(s)")
    assert _snapshot(db_session) == before


@pytest.mark.parametrize("path", ["one", "all"])
def test_a_failed_revoke_still_disconnects(client, db_session, world, path):
    world["revokes"].fail = True
    headers = _bearer(world["tokens"][VICTIM])
    res = (client.delete(f"{API}/banking/connections/{world['gone']}", headers=headers) if path == "one"
           else client.post(f"{API}/banking/disconnect", headers=headers))
    assert res.status_code == 200
    left = {k[0] for k in _snapshot(db_session)["bank_connections"]}
    assert world["gone"].hex not in left
    assert (world["kept"].hex in left) is (path == "one")


@pytest.mark.parametrize("path", ["one", "all"])
def test_the_cost_does_not_grow_with_the_transactions(client, db_session, world, monkeypatch, path):
    """No transaction is read, decrypted or deleted one by one."""
    ctx = user_crypto.current_dek.set(_dek(world["tokens"][VICTIM]))
    try:
        account = db_session.execute(select(Account.id).where(Account.bank_connection_id == world["gone"])).first()[0]
        db_session.add_all([Transaction(account_id=account, external_id=f"many-{i}", transaction_type="debit",
                                        amount=Decimal("1"), description="COFFEE", transaction_date=NOW)
                            for i in range(300)])
        db_session.commit()
        db_session.expunge_all()
    finally:
        user_crypto.current_dek.reset(ctx)
    seen, decrypts, real = [], [], Fernet.decrypt

    def count(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, len(parameters) if executemany else 1))
    monkeypatch.setattr(Fernet, "decrypt", lambda self, *a, **k: decrypts.append(1) or real(self, *a, **k))
    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        headers = _bearer(world["tokens"][VICTIM])
        res = (client.delete(f"{API}/banking/connections/{world['gone']}", headers=headers) if path == "one"
               else client.post(f"{API}/banking/disconnect", headers=headers))
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert res.status_code == 200
    assert [s for s, _ in seen if "transactions" in s] == []
    assert [n for s, n in seen if s.startswith("DELETE")] == [1]  # one statement, whatever the size
    assert len(decrypts) < 30


@pytest.mark.parametrize("path", ["one", "all"])
def test_a_database_error_part_way_rolls_everything_back(client, db_session, world, path):
    """The delete fails inside its cascade, after other rows have gone."""
    before = _snapshot(db_session)
    db_session.connection().exec_driver_sql(
        "CREATE TRIGGER fail_part_way BEFORE DELETE ON card_statements BEGIN SELECT RAISE(ABORT, 'disk trouble'); END")
    db_session.commit()
    headers = _bearer(world["tokens"][VICTIM])
    try:
        with pytest.raises(IntegrityError, match="disk trouble"):
            if path == "one":
                client.delete(f"{API}/banking/connections/{world['gone']}", headers=headers)
            else:
                client.post(f"{API}/banking/disconnect", headers=headers)
        db_session.rollback()  # what closing the request's own session does
        assert _snapshot(db_session) == before
    finally:
        db_session.connection().exec_driver_sql("DROP TRIGGER fail_part_way")
        db_session.commit()


def test_a_bank_connected_while_the_others_are_ending_is_kept(client, db_session, world):
    """Only the banks whose access was ended are deleted."""
    added, end_at_truelayer = [], world["revokes"].handler

    async def connecting(request):
        if not added:
            conn = BankConnection(user_id=uuid.UUID(world["victim"]), provider_id="ob-new", provider_name="New",
                                  access_token="new", refresh_token="new")
            db_session.add(conn)
            db_session.flush()
            added.append(conn.id)
        return await end_at_truelayer(request)
    world["revokes"].handler = connecting
    res = client.post(f"{API}/banking/disconnect", headers=_bearer(world["tokens"][VICTIM]))
    assert (res.status_code, res.json()["message"].split(".")[0]) == (200, "Disconnected 3 bank(s)")
    left = {k[0] for k, r in _snapshot(db_session)["bank_connections"].items() if r["user_id"] == world["victim"]}
    assert left == {added[0].hex}
