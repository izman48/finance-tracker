"""Both engines on one person's own data, side by side.

The old engine still produces every number the screens show. This runs the
new one (app/engine) on the same stored data and reports where the two
differ, so the differences can be explained before any screen moves over.
It changes no money data (working out which bill is a card's repayment can
save a link between them, as the summary does). Remove it with the old
engine.

Besides the two answers it explains the new one: for every plan, the date
that matters now and the transaction that paid it, or that none was found;
and recent transactions that look like a plan's payment but were not linked,
with the reason. Coming up is worked out in the browser today, so only the
new engine's list is here: compare it with the app by eye.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session

from app.engine.line import balance_line, coming_up, next_payday, pay_cycle, safe_to_spend
from app.engine.paid import (
    AT_LEAST, AT_MOST, close_amount, counts, expected, is_late, is_overdue, same_payee, settle,
    shares_a_word,
)
from app.engine.things import IN
from app.services.analytics.common import _today
from app.services.analytics.forecast import get_forecast
from app.services.analytics.spending import get_spending
from app.services.analytics.summary import get_summary
from app.services.engine_reader import read

DAYS_AHEAD = 45
# How far back to look for transactions that look like a plan's payment,
# and at most how many to list (newest first).
LOOKALIKE_DAYS = 45
LOOKALIKE_ROWS = 200
PARTS = ("safe_to_spend", "next_payday", "pay_cycle_start", "line", "late")


def check(db: Session, user) -> dict:
    today = _today()

    summary = get_summary(db, user)
    forecast = get_forecast(db, user, str(DAYS_AHEAD))
    old = {
        "safe_to_spend": summary["safe_to_spend"],
        "next_payday": summary["next_payday"],
        "line": _in_order(
            {"date": point["date"], "name": event["label"], "amount": event["amount"]}
            for point in forecast["timeline"] for event in point["events"]
        ),
        "late": sorted(item["label"] for item in forecast["late_income"] + forecast["late_planned"]),
        "pay_cycle_start": get_spending(db, user, "since_payday")["period_start"],
    }

    got = read(db, user, today)
    payments = expected(got.accounts, got.plans, got.transactions, today, today + timedelta(days=400))
    settled = settle(got.plans, got.transactions)
    cycle = pay_cycle(got.plans, settled, payments, today)
    new = {
        "safe_to_spend": safe_to_spend(got.accounts, payments, today),
        "next_payday": next_payday(payments, today),
        "pay_cycle_start": cycle[0] if cycle else None,
        "line": _in_order(
            {"date": point.date, "name": p.name.removesuffix(" repayment"),
             "amount": p.amount if p.direction == IN else -p.amount}
            for point in balance_line(got.accounts, payments, today, today + timedelta(days=DAYS_AHEAD))
            for p in point.payments
        ),
        "late": sorted(p.name for p in payments if is_late(p, today)),
        "coming_up": [_payment(p, today) for p in coming_up(payments, today, limit=10)],
    }
    return {
        "today": today,
        "old": old,
        "new": new,
        "different": [part for part in PARTS if old[part] != new[part]],
        "plans": _plans(got, payments, today),
        "not_linked": _lookalikes(got, settled, today),
        "left_out": got.left_out,
    }


def _payment(p, today) -> dict:
    return {
        "date": p.date, "name": p.name, "amount": p.amount if p.direction == IN else -p.amount,
        "overdue": is_overdue(p, today), "late": is_late(p, today),
    }


def _plans(got, payments, today) -> list[dict]:
    """For every plan, the payment that matters now (the latest on or
    before today, else the next) and what paid it."""
    txs = {t.id: t for t in got.transactions}
    out = []
    for plan in got.plans:
        own = [p for p in payments if p.plan == plan.id]
        if not own:
            continue
        past = [p for p in own if p.date <= today]
        p = past[-1] if past else own[0]
        paid = txs.get(p.paid_by)
        out.append({
            "plan": plan.name,
            "payee": plan.payee or "(only a name you typed)",
            "date": p.date,
            "amount": p.amount,
            "paid_by": {"date": paid.date, "amount": paid.amount, "payee": paid.payee} if paid else None,
            "skipped": p.skipped,
            "counts": counts(p, today),
        })
    return sorted(out, key=lambda row: (row["date"], row["plan"]))


def _lookalikes(got, settled, today) -> list[dict]:
    """Recent transactions that paid nothing but look like a plan's
    payment, each with why it was not linked. For a plan with only a name
    you typed, a payment of about its amount to a payee that shares no word
    with the name is listed as "might be": only you can say whether it was."""
    out = []
    for tx in got.transactions:
        if tx.id in settled.plan_of or tx.date < today - timedelta(days=LOOKALIKE_DAYS):
            continue
        for plan in got.plans:
            if tx.direction != plan.direction:
                continue
            if plan.payee is not None and same_payee(tx.payee, plan.payee):
                why = (
                    "the amount is not between half and twice the plan's"
                    if not plan.amount * AT_LEAST <= tx.amount <= plan.amount * AT_MOST
                    else "no date of the plan was owed, or near enough"
                )
            elif plan.payee is None and shares_a_word(tx.payee, plan.name):
                why = (
                    "no date of the plan was owed, or near enough" if close_amount(tx.amount, plan.amount)
                    else "the amount is not within £1 or 2% of the plan's"
                )
            elif plan.payee is None and close_amount(tx.amount, plan.amount):
                why = "might be: about the amount, but the payee shares no word with the plan's name"
            else:
                continue
            out.append({"date": tx.date, "payee": tx.payee, "amount": tx.amount, "plan": plan.name, "why": why})
    return sorted(out, key=lambda row: (row["date"], row["plan"]), reverse=True)[:LOOKALIKE_ROWS]


def _in_order(entries) -> list[dict]:
    return sorted(entries, key=lambda e: (e["date"], e["name"], e["amount"]))
