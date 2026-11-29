"""Both engines on one person's own data, side by side.

The old engine still produces every number the screens show. This runs the
new one (app/engine) on the same stored data and reports where the two
differ, so the differences can be explained before any screen moves over.
It only reads. Remove it with the old engine.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session

from app.engine.line import balance_line, next_payday, safe_to_spend
from app.engine.paid import expected, is_late
from app.engine.things import IN
from app.services.analytics.common import _today
from app.services.analytics.forecast import get_forecast
from app.services.analytics.summary import get_summary
from app.services.engine_reader import read

DAYS_AHEAD = 45
PARTS = ("safe_to_spend", "next_payday", "line", "late")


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
    }

    got = read(db, user, today)
    payments = expected(got.accounts, got.plans, got.transactions, today, today + timedelta(days=400))
    new = {
        "safe_to_spend": safe_to_spend(got.accounts, payments, today),
        "next_payday": next_payday(payments, today),
        "line": _in_order(
            {"date": point.date, "name": p.name.removesuffix(" repayment"),
             "amount": p.amount if p.direction == IN else -p.amount}
            for point in balance_line(got.accounts, payments, today, today + timedelta(days=DAYS_AHEAD))
            for p in point.payments
        ),
        "late": sorted(p.name for p in payments if is_late(p, today)),
    }
    return {
        "today": today,
        "old": old,
        "new": new,
        "different": [part for part in PARTS if old[part] != new[part]],
        "left_out": got.left_out,
    }


def _in_order(entries) -> list[dict]:
    return sorted(entries, key=lambda e: (e["date"], e["name"], e["amount"]))
