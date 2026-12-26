"""GET /banking/transactions/facets: same lists as before, less work.

It lists every category and merchant the user has, so it reads the whole
ledger. It must decrypt one name per row, not every encrypted column.
"""
import random
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import jwt
import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import event, text

from app.core import rate_limit, user_crypto
from app.models import Transaction
from tests.integration.test_transactions_endpoint import SECRET, _account, _login, _register, _setup

URL = "/api/v1/banking/transactions/facets"


def _old_rule(rows):
    """The rule the route has always had, over plain rows."""
    return {
        "categories": sorted({c for _, _, c in rows if c}),
        "merchants": sorted({n for n in (m or d for m, d, _ in rows) if n}),
    }


def _seed(client, db, rows):
    user, ctx = _setup(client, db)
    try:
        acc = _account(db, user.id)
        for merchant, description, category in rows:
            db.add(Transaction(
                account_id=acc.id, external_id=f"tx-{uuid.uuid4()}", transaction_type="debit",
                amount=Decimal(5), currency="GBP", description=description, merchant_name=merchant,
                category=category, transaction_date=datetime(2026, 7, 1, tzinfo=timezone.utc),
            ))
        db.commit()
    finally:
        user_crypto.current_dek.reset(ctx)
    db.expire_all()


def test_an_empty_or_missing_merchant_falls_back_to_the_description(client, db_session):
    _seed(client, db_session, [
        ("", "CARD PAYMENT 1", None), (None, "Cash machine", ""), ("Tesco", "TESCO 123", "Groceries"),
        ("tesco", "TESCO 124", "groceries"), ("Tesco", "TESCO 125", "Groceries"), (" ", "blank", " "),
        ("", "", None), ("Émile", "x", "Été"),
    ])
    assert client.get(URL).json() == {
        "categories": [" ", "Groceries", "groceries", "Été"],
        "merchants": [" ", "CARD PAYMENT 1", "Cash machine", "Tesco", "tesco", "Émile"],
    }


@pytest.mark.parametrize("seed", range(5))
def test_random_ledgers_list_the_same_values_as_the_old_rule(client, db_session, seed):
    rng = random.Random(seed)
    names = [None, "", " ", "Tesco", "TESCO", "tesco ", "Café", "Caffè", "£5 shop", "日本", "a" * 200]
    rows = [(rng.choice(names), rng.choice(names[1:]), rng.choice(names)) for _ in range(120)]
    _seed(client, db_session, rows)
    assert client.get(URL).json() == _old_rule(rows)


def test_it_decrypts_one_cell_a_row_with_one_cipher(client, db_session, monkeypatch):
    _seed(client, db_session, [(f"Shop {i}", f"DESC {i}", "Food") for i in range(40)])
    dek = user_crypto.unwrap_session_dek(_claims(client)["dk"])
    counts = {"cells": 0, "ciphers": 0}
    decrypt = Fernet.decrypt

    def counting_decrypt(self, *a, **k):
        counts["cells"] += 1
        return decrypt(self, *a, **k)

    def counting_cipher(key):
        counts["ciphers"] += key == dek
        return Fernet(key)

    monkeypatch.setattr(Fernet, "decrypt", counting_decrypt)
    for module in ("app.core.encryption", "app.routers.banking"):
        monkeypatch.setattr(f"{module}.Fernet", counting_cipher, raising=False)
    assert len(client.get(URL).json()["merchants"]) == 40
    assert counts["ciphers"] == 1
    assert counts["cells"] <= 40 + 5  # one a row, plus the session key's own


def test_it_never_builds_transaction_objects(client, db_session):
    _seed(client, db_session, [("Shop", "DESC", "Food")] * 3)
    db_session.expunge_all()
    loaded = []
    listener = lambda target, _ctx: loaded.append(target)  # noqa: E731
    event.listen(Transaction, "load", listener)
    try:
        assert client.get(URL).status_code == 200
    finally:
        event.remove(Transaction, "load", listener)
    assert loaded == []


def test_two_users_reading_in_turn_each_get_only_their_own(client, db_session):
    _seed(client, db_session, [("Alice Shop", "a", "A")])
    alice = client.headers["Authorization"]
    client.headers.pop("Authorization")
    _register(client, email="other@example.com")
    bob = f"Bearer {_login(client, email='other@example.com')}"
    for _ in range(2):
        assert client.get(URL, headers={"Authorization": alice}).json()["merchants"] == ["Alice Shop"]
        assert client.get(URL, headers={"Authorization": bob}).json() == {"categories": [], "merchants": []}


def test_a_name_under_another_key_fails_closed(client, db_session):
    _seed(client, db_session, [("Shop", "DESC", "Food")])
    other = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    db_session.execute(text("UPDATE transactions SET merchant_name = :c").bindparams(c=other))
    db_session.commit()
    with pytest.raises(InvalidToken):
        client.get(URL)


def test_the_limit_leaves_room_for_the_app():
    assert rate_limit.LIMITS["facets"][0] >= 60


def _claims(client):
    token = client.headers["Authorization"].removeprefix("Bearer ")
    return jwt.decode(token, SECRET, algorithms=["HS256"])
