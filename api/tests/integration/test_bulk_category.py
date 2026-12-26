"""Setting one category on many transactions (Spending > Select page > Set
category): one request, one scan of the ledger, all or nothing, and the same
result as editing the rows one at a time. Synthetic merchants throughout.
"""
import random
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, text

from app.core import rate_limit, user_crypto
from app.core.encryption import UserEncryptedString
from app.models import Account, CategoryRule, Transaction, merchant_match_key
from app.schemas import BULK_CATEGORY_MAX
from app.services import categorization
from tests.clock import TODAY
from tests.integration.test_transactions_endpoint import _account, _dek_from_token, _login, _register, _setup, _tx

URL = "/api/v1/banking/transactions/category"
PATCH = "/api/v1/banking/transactions"


@pytest.fixture
def web(client, db_session):
    user, ctx = _setup(client, db_session)
    yield client, db_session, user, _account(db_session, user.id)
    user_crypto.current_dek.reset(ctx)


def _row(account, merchant, description="d", category=None, locked=False):
    return Transaction(
        id=uuid.uuid4(), account_id=account.id, external_id=f"tx-{uuid.uuid4()}", transaction_type="debit",
        amount=5, currency="GBP", description=description, merchant_name=merchant, category=category,
        category_locked=locked, transaction_date=TODAY - timedelta(days=1),
    )


def _state(db, user_id):
    db.flush()
    db.expire_all()
    txns = {t.id: (t.category, t.category_locked, t.counts_as_override, t.subcategory)
            for t in db.query(Transaction).join(Account).filter(Account.user_id == user_id)}
    rules = sorted((r.pattern, r.category, r.source, r.match_type, r.match_field, r.enabled)
                   for r in db.query(CategoryRule).filter(CategoryRule.user_id == user_id))
    return txns, rules


def _raw(db):
    return {t: sorted(map(tuple, db.execute(text(f"SELECT * FROM {t}")).fetchall()), key=str)
            for t in ("transactions", "category_rules")}


# --- the same result as one at a time --------------------------------------------

def _one_at_a_time(db, user_id, ids, category):
    """The edit as it was before the bulk route (main at 4dc6e18), one PATCH
    per id: kept here as the reference the bulk result must equal."""
    for tid in ids:
        tx = db.get(Transaction, tid)
        tx.category = category or None
        tx.category_locked = bool(tx.category)
        key = merchant_match_key(tx.merchant_name, tx.description)
        if key:
            rule = next((r for r in db.query(CategoryRule).filter(
                CategoryRule.user_id == user_id, CategoryRule.match_type == "exact",
                CategoryRule.source == "learned") if r.pattern == key), None)
            if not tx.category:
                if rule:
                    db.delete(rule)
            else:
                if rule:
                    rule.category, rule.enabled = tx.category, True
                else:
                    db.add(CategoryRule(user_id=user_id, pattern=key, match_type="exact", match_field="any",
                                        category=tx.category, source="learned"))
                for other in db.query(Transaction).join(Account).filter(Account.user_id == user_id).all():
                    if (merchant_match_key(other.merchant_name, other.description) == key and other.id != tx.id
                            and not other.category_locked and other.category != tx.category):
                        other.category = tx.category
        db.flush()


NAMES = ["Tesco", " tesco ", "TESCO", "Cafe", "Zoë's", "", "   ", None]
CATEGORIES = [None, "", "Food", "Travel", "Bills"]


@pytest.mark.parametrize("seed", range(60))
def test_the_result_equals_one_edit_at_a_time(web, seed):
    client, db, user, account = web
    rng = random.Random(seed)
    second = _account(db, user.id, name="Second")
    rows = [_row(rng.choice([account, second]), rng.choice(NAMES), rng.choice(["Tesco", "cafe", "Other", "", "  "]),
                 rng.choice([None, "Food", "Travel"]), rng.random() < 0.3) for _ in range(rng.randint(1, 30))]
    db.add_all(rows)
    for _ in range(rng.randint(0, 5)):  # includes two learned rules for one merchant, and disabled ones
        db.add(CategoryRule(user_id=user.id, pattern=rng.choice(["tesco", "cafe", "other"]),
                            match_type=rng.choice(["exact", "exact", "contains"]), match_field="any",
                            category=rng.choice(["Food", "Travel"]), enabled=rng.random() < 0.7,
                            source=rng.choice(["learned", "learned", "manual", "imported"])))
    db.commit()
    user_id = user.id
    ids = [r.id for r in rng.choices(rows, k=rng.randint(1, 12))]  # with repeats
    category = rng.choice(CATEGORIES)

    before = _state(db, user_id)
    _one_at_a_time(db, user_id, ids, category)
    expected = _state(db, user_id)
    db.rollback()
    assert _state(db, user_id) == before

    res = client.post(URL, json={"transaction_ids": [str(i) for i in ids], "category": category})
    assert res.status_code == 200, res.text
    assert res.json() == {"updated": len(set(ids))}
    assert _state(db, user_id) == expected


@pytest.mark.parametrize("seed", range(20))
def test_a_single_edit_is_unchanged(web, seed):
    client, db, user, account = web
    rng = random.Random(1000 + seed)
    rows = [_row(account, rng.choice(NAMES), rng.choice(["Tesco", "cafe", ""]), rng.choice([None, "Food"]),
                 rng.random() < 0.3) for _ in range(15)]
    db.add_all(rows)
    db.commit()
    user_id, tid, category = user.id, rows[0].id, rng.choice(CATEGORIES)
    _one_at_a_time(db, user_id, [tid], category)
    expected = _state(db, user_id)
    db.rollback()
    assert client.patch(f"{PATCH}/{tid}", json={"category": category}).status_code == 200
    assert _state(db, user_id) == expected


# --- one scan ----------------------------------------------------------------------

def _cost(db, monkeypatch, call):
    """SELECTs and decrypted text cells for one call."""
    count = {"selects": 0, "decrypts": 0}
    real = UserEncryptedString.process_result_value

    def decrypt(self, value, dialect):
        count["decrypts"] += value is not None
        return real(self, value, dialect)

    def statement(conn, cursor, sql, *args):
        count["selects"] += sql.lstrip().upper().startswith("SELECT")
    monkeypatch.setattr(UserEncryptedString, "process_result_value", decrypt)
    event.listen(db.get_bind(), "before_cursor_execute", statement)
    try:
        assert call().status_code == 200
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", statement)
    return count


def test_fifty_rows_cost_one_scan_and_locked_rows_are_not_read(web, monkeypatch):
    client, db, user, account = web
    picked = [_row(account, f"Shop {i}") for i in range(50)]
    others = [_row(account, f"Shop {i % 50}") for i in range(100)]
    locked = [_row(account, f"Shop {i % 50}", category="Mine", locked=True) for i in range(300)]
    db.add_all(picked + others + locked)
    db.commit()
    ids = [str(t.id) for t in picked]

    cost = _cost(db, monkeypatch, lambda: client.post(URL, json={"transaction_ids": ids, "category": "Food"}))

    # Each picked row's own two texts, then one merchant per unlocked row. One
    # at a time this was 50 scans of 900 cells.
    assert cost["decrypts"] <= 50 * 2 + 150 + 20
    assert cost["selects"] <= 10
    assert all(t.category == "Mine" for t in db.query(Transaction).filter(Transaction.id.in_([x.id for x in locked])))


# --- all or nothing ----------------------------------------------------------------

@pytest.fixture
def two_users(client, db_session):
    _register(client, "b@example.com")
    token_b = _login(client, "b@example.com")
    from app.models import User
    user_b = db_session.query(User).filter(User.email == "b@example.com").one()
    ctx = user_crypto.current_dek.set(_dek_from_token(token_b))
    foreign = _tx(db_session, _account(db_session, user_b.id, name="B"), 5, TODAY, merchant="Tesco").id
    user_crypto.current_dek.reset(ctx)

    _register(client, "a@example.com")
    token_a = _login(client, "a@example.com")
    user_a = db_session.query(User).filter(User.email == "a@example.com").one()
    ctx = user_crypto.current_dek.set(_dek_from_token(token_a))
    account = _account(db_session, user_a.id, name="A")
    own = [_tx(db_session, account, 5, TODAY, merchant="Tesco").id for _ in range(3)]
    client.headers["Authorization"] = f"Bearer {token_a}"
    yield client, db_session, own, foreign
    user_crypto.current_dek.reset(ctx)


@pytest.mark.parametrize("category", ["Food", None])
@pytest.mark.parametrize("whose", ["other_user", "unknown"])
@pytest.mark.parametrize("position", [0, 3])
def test_a_foreign_or_unknown_id_is_404_and_nothing_changes(two_users, whose, category, position):
    client, db, own, foreign = two_users
    ids = [str(i) for i in own]
    ids.insert(position, str(foreign if whose == "other_user" else uuid.uuid4()))
    before = _raw(db)
    res = client.post(URL, json={"transaction_ids": ids, "category": category})
    assert res.status_code == 404
    assert res.json()["detail"] == "Transaction not found"  # the same words for both
    db.expire_all()
    assert _raw(db) == before


def test_the_other_users_rows_of_the_same_merchant_are_untouched(two_users):
    client, db, own, foreign = two_users
    assert client.post(URL, json={"transaction_ids": [str(own[0])], "category": "Food"}).status_code == 200
    rows = dict(db.execute(text("SELECT id, category FROM transactions")).fetchall())
    assert rows[foreign.hex] is None
    assert all(rows[i.hex] == "Food" for i in own)


def test_a_failure_part_way_changes_nothing(web, monkeypatch):
    client, db, user, account = web
    txns = [_tx(db, account, 5, TODAY, merchant=f"Shop {i}") for i in range(3)]
    ids = [str(t.id) for t in txns]
    before = _raw(db)

    def boom(*args, **kwargs):
        raise RuntimeError("scan failed")
    monkeypatch.setattr(categorization, "_unlocked_same_merchant", boom)
    with pytest.raises(RuntimeError):
        client.post(URL, json={"transaction_ids": ids, "category": "Food"})
    db.rollback()  # what closing the request's session does
    assert _raw(db) == before


@pytest.mark.parametrize("body", [
    {"transaction_ids": [], "category": "Food"},
    {"transaction_ids": ["not-an-id"], "category": "Food"},
    {"transaction_ids": [str(uuid.UUID(int=i)) for i in range(BULK_CATEGORY_MAX + 1)], "category": "Food"},
    {"transaction_ids": "OWN", "category": "x" * 101},
    {"transaction_ids": "OWN", "category": "Food\x00"},
    {"transaction_ids": "OWN"},  # a missing category never means "clear"
])
def test_a_bad_request_is_422_and_changes_nothing(web, body):
    client, db, user, account = web
    tx = _tx(db, account, 5, TODAY, category="Kept")
    if body["transaction_ids"] == "OWN":
        body = {**body, "transaction_ids": [str(tx.id)]}
    before = _raw(db)
    assert client.post(URL, json=body).status_code == 422
    db.expire_all()
    assert _raw(db) == before


def test_the_cap_itself_is_accepted(web):
    client, db, user, account = web
    rows = [_row(account, "Tesco") for _ in range(BULK_CATEGORY_MAX)]
    db.add_all(rows)
    db.commit()
    res = client.post(URL, json={"transaction_ids": [str(r.id) for r in rows], "category": "Food"})
    assert res.json() == {"updated": BULK_CATEGORY_MAX}
    assert db.query(CategoryRule).count() == 1


# --- who and how often -------------------------------------------------------------

def test_it_needs_a_web_session(client):
    assert client.post(URL, json={"transaction_ids": [str(uuid.uuid4())], "category": "Food"}).status_code == 401


def test_it_is_limited_per_user(web, monkeypatch):
    client, db, user, account = web
    monkeypatch.setitem(rate_limit.LIMITS, "bulk-category", (2, 60))
    body = {"transaction_ids": [str(_tx(db, account, 5, TODAY).id)], "category": "Food"}
    assert [client.post(URL, json=body).status_code for _ in range(3)] == [200, 200, 429]
