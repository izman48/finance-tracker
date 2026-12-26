"""The transaction list decrypts the page it returns, not the whole range.

Date-sorted lists without a filter on encrypted or derived values are counted
and paged in SQL; transfer pairs are found among the rows within a few days of
the page. `min_amount=0` drops nothing but needs every amount, so it still
takes the path that classifies the whole range: the oracle for these tests.
"""
import random
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.core import user_crypto
from app.models import Transaction, User
from app.routers import banking
from tests.integration.test_oauth import _bearer, _connect
from tests.integration.test_transactions_endpoint import _account, _dek_from_token, _setup

URL = "/api/v1/banking/transactions"
NOON = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)


def _row(acc, when, amount="10.00", ttype="debit", **kw):
    return Transaction(
        account_id=acc.id, external_id=f"tx-{uuid.uuid4()}", transaction_type=ttype, amount=Decimal(amount),
        currency="GBP", description=kw.pop("description", "Shop"), transaction_date=when, **kw,
    )


def _seed(db, ctx, rows):
    db.add_all(rows)
    db.commit()
    user_crypto.current_dek.reset(ctx)


def _pages(client, size, **params):
    items, page = [], 1
    while True:
        res = client.get(URL, params={**params, "page": page, "page_size": size})
        assert res.status_code == 200, res.text
        body = res.json()
        assert (body["page"], body["page_size"]) == (page, size)
        items += body["items"]
        if not body["items"]:
            return items, body["total"]
        page += 1


@pytest.fixture
def classified(monkeypatch):
    """How many rows each request classified."""
    seen, real = [], banking.analytics_service.classify_noise
    monkeypatch.setattr(banking.analytics_service, "classify_noise",
                        lambda txns, roles: seen.append(len(txns)) or real(txns, roles))
    return seen


def test_a_page_loads_only_the_rows_near_it(client, db_session, classified):
    user, ctx = _setup(client, db_session)
    acc = _account(db_session, user.id)
    _seed(db_session, ctx, [_row(acc, NOON - timedelta(days=i)) for i in range(300)])

    body = client.get(URL, params={"page": 10, "page_size": 10}).json()
    assert body["total"] == 300 and len(body["items"]) == 10
    assert classified == [14]  # the page's ten days and two either side

    past = client.get(URL, params={"page": 10**30, "page_size": 10}).json()
    assert past["items"] == [] and past["total"] == 300


def test_random_ledgers_match_classifying_the_whole_range(client, db_session, monkeypatch):
    monkeypatch.setattr("app.routers.banking.limit_user", lambda *a: None)
    user, ctx = _setup(client, db_session)
    accs = [_account(db_session, user.id, name="A"), _account(db_session, user.id, name="B"),
            _account(db_session, user.id, name="C", atype="CREDIT_CARD")]
    r = random.Random(11)
    # Few amounts and few distinct times: many pairs, many ties, and gaps of
    # exactly three days (not a pair) next to a second less (a pair).
    _seed(db_session, ctx, [
        _row(r.choice(accs), NOON - timedelta(days=r.randrange(30), seconds=r.choice([0, 0, 1, 43200])),
             r.choice(["10.00", "10.01", "10.02", "55.00"]), r.choice(["debit", "credit"]),
             description=r.choice(["Shop", "AMEX PAYMENT"]),
             category=r.choice([None, "", "Groceries", "transfer", "Uncategorized"]),
             counts_as_override=r.choice([None] * 6 + ["spending", "transfer", "card_payment"]))
        for _ in range(160)
    ])
    first, last = (NOON - timedelta(days=20)).date(), (NOON - timedelta(days=8)).date()
    for params in (
        {}, {"sort_dir": "asc"}, {"type": "credit"}, {"type": "other"},
        {"category": ["Uncategorized"]}, {"category": ["Groceries", ""]}, {"category": ["a\x00b"]},
        {"date_from": first, "date_to": last}, {"date_from": first, "date_to": last, "type": "debit", "sort_dir": "asc"},
        {"date_to": first - timedelta(days=60)},
    ):
        whole = _pages(client, 100, min_amount=0, **params)
        for size in (1, 7, 100) if not params else (7,):
            assert _pages(client, size, **params) == whole, (params, size)
    everything, total = _pages(client, 100)
    assert total == len({i["id"] for i in everything}) == 160
    assert {i["excluded_reason"] for i in everything} == {None, "internal_transfer", "card_payment"}


@pytest.mark.parametrize("gap,paired", [
    (timedelta(days=3) - timedelta(seconds=1), True), (timedelta(days=3), False),
])
@pytest.mark.parametrize("sort_dir", ["asc", "desc"])
def test_a_pair_split_across_pages_or_the_range_edge(client, db_session, gap, paired, sort_dir):
    user, ctx = _setup(client, db_session)
    a, b = _account(db_session, user.id, name="A"), _account(db_session, user.id, name="B")
    _seed(db_session, ctx, [_row(a, NOON, "500.00"), _row(b, NOON - gap, "500.00", "credit")])
    reason = "internal_transfer" if paired else None
    for page in (1, 2):
        [item] = client.get(URL, params={"page": page, "page_size": 1, "sort_dir": sort_dir}).json()["items"]
        assert item["excluded_reason"] == reason
    # The other leg is outside the requested range: never seen, as before.
    [item] = client.get(URL, params={"date_from": NOON.date()}).json()["items"]
    assert item["excluded_reason"] is None


def test_only_the_web_app_may_ask_for_a_large_page(client, db_session):
    web, _, tokens = _connect(client)
    user = db_session.query(User).one()
    ctx = user_crypto.current_dek.set(_dek_from_token(web))
    acc = _account(db_session, user.id)
    _seed(db_session, ctx, [_row(acc, NOON - timedelta(hours=i)) for i in range(150)])

    big = client.get(URL, params={"page_size": banking.EXPORT_PAGE_SIZE}, headers=_bearer(web))
    assert big.status_code == 200 and len(big.json()["items"]) == 150
    assert client.get(URL, params={"page_size": banking.EXPORT_PAGE_SIZE + 1}, headers=_bearer(web)).status_code == 422
    claude = _bearer(tokens["access_token"])
    assert client.get(URL, params={"page_size": 100}, headers=claude).status_code == 200
    assert client.get(URL, params={"page_size": 101}, headers=claude).status_code == 422
