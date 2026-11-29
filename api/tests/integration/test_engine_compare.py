"""The old engine and the new one on the same data.

Each case is written once, in plain terms: accounts, plans, transactions
and today's date. It is then given to the old engine (as database rows, read
through the same routes the screens use) and to the new one (app/engine).

Where the two disagree, the case is listed in DIFFERENT, and
ENGINE_DIFFERENCES.md says what each engine gives and which is right. A
difference that is not listed fails this test, and so does a listed one that
has gone away. To print both answers for every case:

    SHOW=1 pytest tests/integration/test_engine_compare.py

This file goes when the old engine does.
"""
import json
import os
import sys
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from app.engine import things as new
from app.engine.kinds import decide_kinds
from app.engine.line import balance_line, next_payday, pay_cycle, safe_to_spend, warnings
from app.engine.paid import expected, is_late, settle
from app.engine.totals import money_out_of_bank, net_worth, spending
from app.models import AccountSetting, AuditEntry, CommitmentRule, PlannedItem
from app.services.analytics.commitments import _match_key
from app.services.engine_reader import read
from tests.integration.test_oauth import _bearer
from tests.integration.test_planned_matching import API, World
from tests.integration.test_transactions_endpoint import _account, _tx

IN, OUT = new.IN, new.OUT


def day(d: int, month: int = 3) -> date:
    return date(2027, month, d)  # a year in which February has 28 days


# --- a case, in plain terms ----------------------------------------------------

@dataclass(frozen=True)
class P:
    """A plan. `every` is "month", "week" or None (once)."""

    name: str
    amount: int
    first: date
    direction: str = OUT
    every: str | None = "month"
    salary: bool = False
    times: int | None = None  # instalments: how many payments
    total: int | None = None  # instalments: the whole amount
    account: str = "current"
    replaces: str | None = None  # instalments: the purchase they stand in for
    # The old engine keeps a plan's next date, not its first. Where the two
    # are not the same day, this is the date its row would hold.
    next: date | None = None


@dataclass(frozen=True)
class T:
    """A transaction."""

    id: str
    amount: int
    on: date
    payee: str
    direction: str = OUT
    account: str = "current"


@dataclass(frozen=True)
class Card:
    owes: int
    day: int = 20
    fixed: int | None = None  # None: paid in full


SALARY = P("Salary", 2000, day(25, 2), IN, salary=True, next=day(25))
PHONE = P("Phone", 30, day(15))


@dataclass(frozen=True)
class Case:
    title: str
    plans: tuple = (SALARY, PHONE)
    txs: tuple = ()
    today: date = day(10)
    balance: int = 1000
    card: Card | None = None
    second: int | None = None  # a second current account holding this much
    savings: int | None = None
    days: int = 45  # how far ahead to read the line
    period: tuple | None = None  # compare spending between these two dates
    last_pay: date | None = day(25, 2)  # the salary arrived on this day

    @property
    def all_txs(self) -> tuple:
        pay = (T("last pay", 2000, self.last_pay, "Salary", IN),) if self.last_pay else ()
        return pay + self.txs


PARTS = ("safe", "payday", "cycle", "line", "late", "short", "spent", "worth")


@dataclass
class Answer:
    safe: D
    payday: date | None
    line: list = field(default_factory=list)  # (date, name, amount with its sign)
    late: list = field(default_factory=list)  # names of income shown as late
    short: list = field(default_factory=list)  # (account, date) it first goes below zero
    spent: tuple | None = None  # (purchases, purchases and bills, out of the bank)
    worth: D = D(0)  # net worth
    cycle: date | None = None  # the day this pay cycle started

    def differs_from(self, other: "Answer") -> list[str]:
        return [name for name in PARTS
                if getattr(self, name) != getattr(other, name)]


# --- the old engine ---------------------------------------------------------------

def store(case: Case, client, db, monkeypatch):
    """Put the case in the database the way the app stores it today. Returns
    the signed-in test user and the name of each account by its id."""
    for module in list(sys.modules.values()):
        if getattr(module, "__name__", "").startswith("app.") and hasattr(module, "_today"):
            monkeypatch.setattr(module, "_today", lambda: case.today)
    w = World(client, db, email=f"{uuid.uuid4().hex}@example.com")

    def build():
        accounts = {"current": w.current}
        w.current.current_balance = D(case.balance)
        if case.second is not None:
            accounts["second"] = _account(db, w.user.id, name="Second", balance=str(case.second))
        if case.savings is not None:
            accounts["savings"] = _account(db, w.user.id, atype="SAVINGS", name="Savings", balance=str(case.savings))
        if case.card:
            accounts["card"] = _account(db, w.user.id, atype="CREDIT_CARD", name="Card", balance=str(case.card.owes))
            db.add(AccountSetting(
                user_id=w.user.id, account_id=accounts["card"].id, role="credit",
                repayment_cadence="monthly", repayment_day=case.card.day,
                repayment_strategy="fixed" if case.card.fixed else "full_balance",
                repayment_fixed_amount=D(case.card.fixed) if case.card.fixed else None,
                pay_from_account_id=w.current.id,
            ))
        made = {}
        for t in case.all_txs:
            made[t.id] = _tx(db, accounts[t.account], t.amount, t.on,
                             ttype="debit" if t.direction == OUT else "credit", merchant=t.payee)
        for p in case.plans:
            way = "expense" if p.direction == OUT else "income"
            account_id = accounts[p.account].id
            if p.times:
                db.add(PlannedItem(
                    user_id=w.user.id, name=p.name, direction=way, kind="installment_plan", start_date=p.first,
                    total_amount=D(p.total), installments=p.times, cadence="monthly", account_id=account_id,
                    source_transaction_id=made[p.replaces].id if p.replaces else None,
                ))
            elif p.every is None:
                db.add(PlannedItem(user_id=w.user.id, name=p.name, direction=way, kind="one_off",
                                   start_date=p.first, amount=D(p.amount), account_id=account_id))
            else:
                db.add(CommitmentRule(
                    user_id=w.user.id, direction=way, label=p.name, amount=D(p.amount),
                    cadence="monthly" if p.every == "month" else "weekly", next_date=p.next or p.first,
                    source="detected", status="confirmed", is_payday=p.salary, account_id=account_id,
                    match_key=_match_key(way, p.name),
                    # Made the day before it starts, so nothing is expected earlier.
                    created_at=datetime.combine(p.first - timedelta(days=1), datetime.min.time(), timezone.utc),
                ))
        db.commit()
        return {str(a.id): name for name, a in accounts.items()}

    return w, w.as_user(build)


def ask_old(case: Case, client, db, monkeypatch) -> Answer:
    w, names = store(case, client, db, monkeypatch)

    def get(path, **params):
        res = client.get(f"{API}{path}", params=params, headers=_bearer(w.web))
        assert res.status_code == 200, res.text
        return res.json()

    summary = get("/analytics/summary")
    forecast = get("/analytics/forecast", horizon=str(case.days))
    answer = Answer(
        safe=D(summary["safe_to_spend"]),
        payday=date.fromisoformat(summary["next_payday"]) if summary["next_payday"] else None,
        line=sorted((date.fromisoformat(pt["date"]), e["label"], D(e["amount"]))
                    for pt in forecast["timeline"] for e in pt["events"]),
        late=sorted(li["label"] for li in forecast["late_income"] + forecast["late_planned"]),
        short=sorted((names.get(b["account_id"]), date.fromisoformat(b["date"])) for b in forecast["account_breaches"]),
        worth=D(summary["net_worth"]),
    )
    if any(p.salary for p in case.plans):
        answer.cycle = date.fromisoformat(get("/analytics/spending", period="since_payday")["period_start"])
    if case.period:
        frm, to = (d.isoformat() for d in case.period)

        def total(**params):
            return D(get("/analytics/spending", period="custom", frm=frm, to=to, **params)["total_spent"])

        answer.spent = (
            total(lens="purchases", exclude_commitments="true"), total(lens="purchases"), total(lens="money_out"),
        )
    return answer


# --- the new engine ---------------------------------------------------------------

def ask_new(case: Case) -> Answer:
    return answer(case, *things_of(case))


def things_of(case: Case):
    accounts = [new.Account("current", "Current", new.CURRENT, D(case.balance))]
    if case.second is not None:
        accounts.append(new.Account("second", "Second", new.CURRENT, D(case.second)))
    if case.savings is not None:
        accounts.append(new.Account("savings", "Savings", new.SAVINGS, D(case.savings)))
    if case.card:
        accounts.append(new.Account(
            "card", "Card", new.CARD, D(case.card.owes),
            repayment=new.CardRepayment(case.card.day, "current", case.card.fixed and D(case.card.fixed)),
        ))
    plans = [
        new.Plan(
            # A repeating plan was found in your history, so it has the
            # bank's payee; a one-off or instalments only a name you typed.
            p.name, p.name, p.name if p.every and not p.times else None, p.direction, D(p.amount), p.account,
            p.first,
            repeat={"month": new.MONTHLY, "week": new.WEEKLY, None: None}[p.every] if not p.times else new.MONTHLY,
            times=p.times, total=p.total and D(p.total), is_salary=p.salary,
            replaces=p.replaces, card="card" if p.replaces and case.card else None,
        )
        for p in case.plans
    ]
    txs = [new.Transaction(t.id, t.account, t.on, D(t.amount), t.direction, t.payee) for t in case.all_txs]
    return accounts, plans, txs


def answer(case: Case, accounts, plans, txs, names=None) -> Answer:
    """The new engine's answer. `names` gives each account's name by its id,
    for data read from the database."""
    until = case.today + timedelta(days=case.days)
    exp = expected(accounts, plans, txs, case.today, case.today + timedelta(days=400))
    cycle = pay_cycle(plans, settle(plans, txs), exp, case.today)
    out = Answer(
        safe=safe_to_spend(accounts, exp, case.today),
        payday=next_payday(exp, case.today),
        line=sorted((pt.date, p.name.removesuffix(" repayment"), p.amount if p.direction == IN else -p.amount)
                    for pt in balance_line(accounts, exp, case.today, until) for p in pt.payments),
        late=sorted(p.name for p in exp if is_late(p, case.today)),
        short=sorted(((names or {}).get(str(w.account), w.account), w.date)
                     for w in warnings(accounts, exp, case.today, until) if w.account),
        worth=net_worth(accounts), cycle=cycle and cycle[0],
    )
    if case.period:
        settled = settle(plans, txs)
        kinds = decide_kinds(txs, accounts, plans, settled)
        txs = [replace(t, kind=kinds[t.id], plan=settled.plan_of.get(t.id)) for t in txs]
        out.spent = (
            spending(txs, plans, *case.period),
            spending(txs, plans, *case.period, with_bills=True),
            sum(money_out_of_bank(txs, accounts, *case.period).values(), D(0)),
        )
    return out


# --- the cases -------------------------------------------------------------------

WATER = P("Water", 50, day(9))
RENT_APRIL = P("Rent", 600, day(1, 4))
SOFA = P("Sofa", 300, day(15), times=3, total=900)
PHONE_PAID = T("phone", 30, day(15), "Phone")

CASES = {
    # Bills around today.
    "plain": Case("Only the phone is due before payday"),
    "due_today": Case("A bill is due today and not yet taken", (SALARY, PHONE, P("Water", 50, day(10)))),
    "taken_today": Case("A bill due today was taken today",
                        (SALARY, PHONE, P("Water", 50, day(10))), (T("t", 50, day(10), "Water"),), balance=950),
    "taken_early": Case("The phone, due on the 15th, was taken today",
                        txs=(T("t", 30, day(10), "Phone"),), balance=970),
    "due_yesterday": Case("A bill was due yesterday and has not been taken", (SALARY, PHONE, WATER)),
    "paid_late": Case("A bill due two days ago was taken today",
                      (SALARY, PHONE, P("Water", 50, day(8))), (T("t", 50, day(10), "Water"),), balance=950),
    "missed_a_month": Case("The gym was due on 1 February and 1 March and never taken",
                           (SALARY, PHONE, P("Gym", 40, day(1, 2)))),
    "underpaid": Case("Rent of £600 was due yesterday; £20 went to the landlord",
                      (SALARY, PHONE, P("Rent", 600, day(9))), (T("t", 20, day(9), "Rent"),), balance=980),
    "weekly_missed_one": Case("A weekly £10 was missed on the 3rd and paid on the 9th",
                              (SALARY, P("Milk", 10, day(3), every="week")), (T("t", 10, day(9), "Milk"),),
                              balance=990),
    # Payday and income.
    "bill_on_payday": Case("Rent is due on payday", (SALARY, PHONE, P("Rent", 600, day(25)))),
    "income_before_bill": Case("£300 comes in on the 12th and £1,100 goes out on the 14th",
                               (SALARY, P("Freelance", 300, day(12), IN), P("Tax", 1100, day(14), every=None))),
    "income_after_bill": Case("£1,100 goes out on the 12th and £300 comes in on the 14th",
                              (SALARY, P("Freelance", 300, day(14), IN), P("Tax", 1100, day(12), every=None))),
    "salary_early": Case("Salary due on the 25th arrived on the 20th; today is the 21st",
                         (SALARY, PHONE, RENT_APRIL), (PHONE_PAID, T("t", 2000, day(20), "Salary", IN)),
                         today=day(21), balance=2970),
    "salary_a_day_early": Case("Salary due on the 25th arrived on the 24th; today is the 24th",
                               (SALARY, PHONE, RENT_APRIL), (PHONE_PAID, T("t", 2000, day(24), "Salary", IN)),
                               today=day(24), balance=2970),
    "salary_two_days_behind": Case("Salary due on the 25th has not arrived; today is the 27th",
                                   (SALARY, PHONE, RENT_APRIL), (PHONE_PAID,), today=day(27), balance=400),
    "salary_late": Case("Salary due on the 25th has not arrived; today is the 29th",
                        (SALARY, PHONE, RENT_APRIL), (PHONE_PAID,), today=day(29), balance=400),
    "payday_today": Case("Payday is today and the salary has not arrived yet",
                         (SALARY, PHONE, RENT_APRIL), (PHONE_PAID,), today=day(25), balance=400),
    "two_incomes": Case("Salary on the 25th and a regular £300 on the 12th",
                        (SALARY, PHONE, P("Freelance", 300, day(12), IN))),
    "no_salary": Case("No salary plan", (PHONE, RENT_APRIL), last_pay=None),
    # One-offs and instalments.
    "one_off": Case("A one-off £250 on the 18th", (SALARY, PHONE, P("Garage", 250, day(18), every=None))),
    "one_off_overdue": Case("A one-off £250 was due on the 7th and has not been paid",
                            (SALARY, PHONE, P("Garage", 250, day(7), every=None))),
    "one_off_paid": Case("A one-off £250 due on the 12th was paid today",
                         (SALARY, PHONE, P("Garage", 250, day(12), every=None)),
                         (T("t", 250, day(10), "Garage"),), balance=750),
    "one_off_paid_less": Case("A one-off £250 due on the 12th was paid today, as £230",
                              (SALARY, PHONE, P("Garage", 250, day(12), every=None)),
                              (T("t", 230, day(10), "Garage"),), balance=770),
    "instalments": Case("£900 in three monthly payments from the 15th", (SALARY, SOFA), days=80),
    "instalments_uneven": Case("£100 in three monthly payments from the 15th",
                               (SALARY, P("Lamp", 33, day(15), times=3, total=100)), days=80),
    "month_end": Case("A bill on the 31st, first due 31 January; today is 10 January",
                      (P("Salary", 2000, date(2026, 12, 25), IN, salary=True, next=day(25, 1)),
                       P("Loan", 100, day(31, 1))),
                      today=day(10, 1), days=85, last_pay=date(2026, 12, 25)),
    # Cards.
    "card_in_full": Case("The card owes £400 and is paid in full on the 20th", card=Card(400)),
    "card_fixed": Case("The card owes £400 and is paid £150 a month", card=Card(400, fixed=150), days=80),
    "card_owes_nothing": Case("The card owes nothing", card=Card(0)),
    "card_with_instalments": Case(
        "The card owes £1,300, of which £900 is a sofa being paid in three instalments",
        (SALARY, P("Sofa", 300, day(15), times=3, total=900, replaces="sofa")),
        (T("sofa", 900, day(2), "Sofa Shop", account="card"),), card=Card(1300), days=80,
    ),
    # More than one account.
    "two_accounts": Case("An £80 bill is due from a second account holding £50",
                         (SALARY, P("Insurance", 80, day(12), account="second")), balance=950, second=50),
    "savings": Case("£5,000 in savings", savings=5000),
    # Spending.
    "spending": Case(
        "A month of spending: purchases, rent, a move to savings and a card repayment",
        (SALARY, P("Rent", 600, day(1))),
        (
            T("coffee", 3, day(2), "Cafe"), T("groceries", 50, day(3), "Supermarket"),
            T("shoes", 20, day(4), "Shoe Shop", account="card"), T("rent", 600, day(1), "Rent"),
            T("to savings", 200, day(5), "Savings"), T("into savings", 200, day(5), "Current", IN, "savings"),
            T("card out", 400, day(6), "Card Co"), T("card in", 400, day(6), "Payment received", IN, "card"),
        ),
        card=Card(20), savings=200, period=(day(1), day(10)),
    ),
    "spending_instalments": Case(
        "A £900 sofa bought on the card on the 2nd, turned into three payments; the first is paid, so the card owes £600",
        (SALARY, P("Sofa", 300, day(5), times=3, total=900, replaces="sofa")),
        (T("sofa", 900, day(2), "Sofa Shop", account="card"), T("first", 300, day(5), "Sofa")),
        card=Card(600), balance=700, period=(day(1), day(10)), days=80,
    ),
}

# Cases where the two engines give different answers: the parts that differ.
# ENGINE_DIFFERENCES.md says what each engine gives and which is right.
DIFFERENT: dict[str, list[str]] = {
    # The old engine is wrong.
    "due_today": ["line"],
    "taken_today": ["safe"],
    "taken_early": ["safe", "line"],
    "weekly_missed_one": ["line"],
    "due_yesterday": ["safe", "line"],
    "salary_early": ["safe", "payday", "cycle", "line"],
    "salary_a_day_early": ["safe", "payday", "cycle", "line"],
    "payday_today": ["cycle", "line", "short"],
    "one_off_overdue": ["line"],
    "instalments_uneven": ["line"],
    "month_end": ["line"],
    # The rule was changed on purpose (the decisions in ENGINE_DESIGN.md).
    "income_before_bill": ["safe"],
    "two_incomes": ["safe"],
    "underpaid": ["safe", "line"],
    "missed_a_month": ["safe", "line"],
    "card_with_instalments": ["safe", "line", "short"],
    "spending_instalments": ["safe", "line"],
    # The same numbers; the new engine calls the salary late a few days sooner.
    "salary_two_days_behind": ["late"],
}


@pytest.mark.parametrize("key", list(CASES))
def test_both_engines(key, client, db_session, monkeypatch, capsys):
    case = CASES[key]
    old, now = ask_old(case, client, db_session, monkeypatch), ask_new(case)
    parts = old.differs_from(now)
    lines = [f"== {key}: {case.title}  [{'DIFFERENT: ' + ', '.join(parts) if parts else 'same'}]"]
    for name in PARTS:
        a, b = getattr(old, name), getattr(now, name)
        if name in parts:
            lines += [f"   {name:6s} old: {show(a)}", f"   {'':6s} new: {show(b)}"]
        elif a not in (None, []) and name != "worth":
            lines.append(f"   {name:6s} both: {show(a)}")
    report = "\n".join(lines)
    if os.environ.get("SHOW"):
        with capsys.disabled():
            print("\n" + report)
    assert parts == DIFFERENT.get(key, []), report


@pytest.mark.parametrize("key", list(CASES))
def test_reading_the_database_gives_the_same_answer(key, client, db_session, monkeypatch):
    """The reader turns today's stored rows into the new engine's things.
    Stored and read back, each case gives the answer it gives directly."""
    case = CASES[key]
    w, names = store(case, client, db_session, monkeypatch)
    got = w.as_user(lambda: read(db_session, w.user, case.today))
    assert got.left_out == []
    assert answer(case, got.accounts, got.plans, got.transactions, names).differs_from(ask_new(case)) == []


@pytest.mark.parametrize("key", ["plain", "due_yesterday", "taken_early", "card_with_instalments"])
def test_the_signed_in_check_shows_both_answers(key, client, db_session, monkeypatch):
    case = CASES[key]
    w, _ = store(case, client, db_session, monkeypatch)
    res = client.get(f"{API}/analytics/engine-check", headers=_bearer(w.web))
    assert res.status_code == 200, res.text
    body = res.json()
    old, now = ask_old(case, client, db_session, monkeypatch), ask_new(case)
    assert D(body["old"]["safe_to_spend"]) == old.safe and D(body["new"]["safe_to_spend"]) == now.safe
    assert [(e["name"], D(e["amount"])) for e in body["new"]["line"]] == [
        (n, a) for d, n, a in now.line if d <= case.today + timedelta(days=45)  # the check looks 45 days ahead
    ]
    assert ("safe_to_spend" in body["different"]) == ("safe" in DIFFERENT.get(key, []))
    assert ("line" in body["different"]) == ("line" in DIFFERENT.get(key, []))
    assert body["left_out"] == []
    assert ("pay_cycle_start" in body["different"]) == ("cycle" in DIFFERENT.get(key, []))


def test_the_check_says_what_paid_each_plan_and_what_did_not(client, db_session, monkeypatch):
    case = Case(
        "The phone was paid today; £400 went to the phone company too",
        txs=(T("phone", 30, day(10), "Phone"), T("big", 400, day(9), "Phone")), balance=570,
    )
    w, _ = store(case, client, db_session, monkeypatch)
    body = client.get(f"{API}/analytics/engine-check", headers=_bearer(w.web)).json()
    phone = next(row for row in body["plans"] if row["plan"] == "Phone")
    assert phone["paid_by"]["date"] == "2027-03-10" and not phone["counts"]
    assert [(row["amount"], row["plan"]) for row in body["not_linked"]] == [("400", "Phone")]
    assert "half and twice" in body["not_linked"][0]["why"]
    assert body["new"]["coming_up"][0]["name"] == "Salary"


def _claude_wrote(db, w, target_kind, tool, target_id, changes):
    """A change Claude made through its connection, not yet accepted."""
    db.add(AuditEntry(
        user_id=w.user.id, kind="write", tool=tool, target_kind=target_kind, target_id=target_id,
        target_label="x", changes=json.dumps(changes), client_id="claude", created_target=tool.startswith("add"),
    ))
    db.commit()


def _read_back(case, client, db, monkeypatch, change):
    w, _ = store(case, client, db, monkeypatch)

    def go():
        change(w)
        return read(db, w.user, case.today)

    return w.as_user(go)


def test_a_change_claude_made_is_not_seen_until_accepted(client, db_session, monkeypatch):
    """Claude lowered the phone to £10. Until you accept, the engine reads £30."""
    def lower(w):
        rule = next(r for r in db_session.query(CommitmentRule).filter_by(user_id=w.user.id) if r.label == "Phone")
        rule.amount = D(10)
        _claude_wrote(db_session, w, "commitment", "update_commitment", rule.id,
                      [{"field": "amount", "before": "30", "after": "10"}])

    got = _read_back(CASES["plain"], client, db_session, monkeypatch, lower)
    assert next(p for p in got.plans if p.name == "Phone").amount == D(30)
    assert got.left_out == ["Phone: Claude's change to it, until you accept it"]
    assert answer(CASES["plain"], got.accounts, got.plans, got.transactions).safe == ask_new(CASES["plain"]).safe


def test_a_payment_claude_added_is_left_out_until_accepted(client, db_session, monkeypatch):
    def add(w):
        item = PlannedItem(user_id=w.user.id, name="Gift", direction="income", kind="one_off",
                           start_date=day(12), amount=D(500), created_via="mcp")
        db_session.add(item)
        db_session.commit()
        _claude_wrote(db_session, w, "planned_event", "add_planned_event", item.id, [])

    got = _read_back(CASES["plain"], client, db_session, monkeypatch, add)
    assert "Gift" not in [p.name for p in got.plans]
    assert got.left_out == ["Gift: added by Claude, until you accept it"]


def test_a_payment_claude_removed_still_counts_until_accepted(client, db_session, monkeypatch):
    def remove(w):
        item = PlannedItem(user_id=w.user.id, name="Garage", direction="expense", kind="one_off",
                           start_date=day(18), amount=D(250), active=False)
        db_session.add(item)
        db_session.commit()
        _claude_wrote(db_session, w, "planned_event", "remove_planned_event", item.id,
                      [{"field": "active", "before": True, "after": False}])

    got = _read_back(CASES["plain"], client, db_session, monkeypatch, remove)
    assert "Garage" in [p.name for p in got.plans]


def test_instalments_for_a_purchase_long_ago_still_know_the_card(client, db_session, monkeypatch):
    """A 24-month plan in its 14th month: the purchase is older than the
    transactions the reader looks at, and the card must still not ask for it."""
    old = T("sofa", 900, date(2025, 12, 2), "Sofa Shop", account="card")
    case = Case("Instalments for a purchase made 15 months ago",
                (SALARY, P("Sofa", 300, day(15), times=3, total=900, replaces="sofa")), (old,), card=Card(1300))
    got = _read_back(case, client, db_session, monkeypatch, lambda w: None)
    sofa = next(p for p in got.plans if p.name == "Sofa")
    assert sofa.card is not None


def test_the_check_shows_nothing_of_anyone_else(client, db_session, monkeypatch):
    """Another person's bills, planned payments, Claude's changes to them and
    an old instalment purchase stay out of your check."""
    theirs = Case(
        "Someone else's data",
        (P("Secret Salary", 2000, day(25), IN, salary=True), P("Secret Rent", 600, day(1, 4)),
         P("Secret Garage", 250, day(18), every=None),
         P("Secret Sofa", 300, day(15), times=3, total=900, replaces="secret buy")),
        (T("secret buy", 900, date(2025, 12, 2), "Secret Shop", account="card"),
         T("secret pay", 600, day(1), "Secret Rent")),
        card=Card(1300),
    )
    other, _ = store(theirs, client, db_session, monkeypatch)

    def claude_changes():
        rule = next(r for r in db_session.query(CommitmentRule).filter_by(user_id=other.user.id)
                    if r.label == "Secret Rent")
        _claude_wrote(db_session, other, "commitment", "update_commitment", rule.id,
                      [{"field": "amount", "before": "600", "after": "500"}])

    other.as_user(claude_changes)
    me, _ = store(CASES["plain"], client, db_session, monkeypatch)
    res = client.get(f"{API}/analytics/engine-check", headers=_bearer(me.web))
    assert res.status_code == 200, res.text
    assert "Secret" not in res.text
    assert res.json()["left_out"] == []


def test_the_check_is_for_the_web_session_only(client, db_session, monkeypatch):
    w, _ = store(CASES["plain"], client, db_session, monkeypatch)
    assert client.get(f"{API}/analytics/engine-check").status_code == 401
    assert client.get(f"{API}/analytics/engine-check", headers=_bearer(w.mcp)).status_code in (401, 403)


def test_what_the_reader_cannot_carry_is_listed(client, db_session, monkeypatch):
    """A card repaid every three months is not something the new engine can
    express yet, so the reader says so and gives the card no repayment."""
    case = CASES["card_in_full"]
    w, _ = store(case, client, db_session, monkeypatch)

    def every_three_months():
        setting = db_session.query(AccountSetting).filter(AccountSetting.user_id == w.user.id).one()
        setting.repayment_cadence = "every_n_months"
        db_session.commit()
        return read(db_session, w.user, case.today)

    got = w.as_user(every_three_months)
    assert len(got.left_out) == 1 and got.left_out[0].startswith("Card:")
    assert all(a.repayment is None for a in got.accounts)


def show(value):
    if isinstance(value, list):
        return "; ".join(
            " ".join(f"{x:%-d %b}" if isinstance(x, date) else str(x) for x in item) if isinstance(item, tuple)
            else str(item) for item in value
        ) or "nothing"
    if isinstance(value, date):
        return f"{value:%-d %b}"
    if isinstance(value, tuple):
        return " / ".join(str(v) for v in value)
    return str(value)
