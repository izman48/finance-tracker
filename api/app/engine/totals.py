"""Totals over transactions and accounts: spending, money out of the bank,
budgets and net worth.

Every transaction must already have its kind and its plan link (see
`kinds.decided`). One without a kind is refused, never quietly left out."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Iterable

from .things import BILL, CARD, CURRENT, OUT, PURCHASE, Account, Id, Plan, Transaction


def _replaced(plans: list[Plan]) -> set[Id]:
    """Purchases that were turned into instalments. They are counted through
    their payments, so the purchase itself is left out."""
    return {p.replaces for p in plans if p.replaces is not None}


class NoKind(ValueError):
    """A transaction reached a total before its kind was decided."""


def _with_kinds(transactions: list[Transaction], start: date, end: date) -> list[Transaction]:
    chosen = [t for t in transactions if start <= t.date <= end]
    missing = [t.id for t in chosen if t.kind is None]
    if missing:
        raise NoKind(f"{len(missing)} transactions have no kind yet")
    return chosen


def category_of(tx: Transaction, plans: list[Plan]) -> str | None:
    """An instalment takes the category of the purchase it is paying for."""
    plan = next((p for p in plans if p.id == tx.plan and p.category), None)
    return plan.category if plan else tx.category


def spending(
    transactions: list[Transaction], plans: list[Plan], start: date, end: date,
    with_bills: bool = False, category: str | None = None,
) -> Decimal:
    """Purchases between two dates (and bills too, if asked)."""
    kinds = (PURCHASE, BILL) if with_bills else (PURCHASE,)
    replaced = _replaced(plans)
    return sum(
        (t.amount for t in _with_kinds(transactions, start, end)
         if t.kind in kinds and t.direction == OUT and t.id not in replaced
         and (category is None or category_of(t, plans) == category)),
        Decimal(0),
    )


def money_out_of_bank(
    transactions: list[Transaction], accounts: list[Account], start: date, end: date,
) -> dict[str, Decimal]:
    """Everything that left your current accounts between two dates, by
    kind. Card purchases are not in it: that money has not left the bank."""
    current = {a.id for a in accounts if a.type == CURRENT}
    by_kind: dict[str, Decimal] = {}
    for t in _with_kinds(transactions, start, end):
        if t.account in current and t.direction == OUT:
            by_kind[t.kind] = by_kind.get(t.kind, Decimal(0)) + t.amount
    return by_kind


@dataclass(frozen=True)
class Budget:
    spent: Decimal
    left: Decimal
    over: Decimal


def budget(
    transactions: list[Transaction], plans: list[Plan], category: str, limit: Decimal, start: date, end: date,
) -> Budget:
    """A limit on purchases in one category for one pay cycle. Bills never
    count against a budget."""
    spent = spending(transactions, plans, start, end, category=category)
    return Budget(spent, max(limit - spent, Decimal(0)), max(spent - limit, Decimal(0)))


def net_worth(accounts: list[Account], owned: Iterable[Decimal] = (), owed: Iterable[Decimal] = ()) -> Decimal:
    """What you own minus what you owe. `owned` and `owed` are things with
    no bank account: a house, a mortgage."""
    total = sum(owned, Decimal(0)) - sum(owed, Decimal(0))
    for a in accounts:
        total += -a.balance if a.type == CARD else a.balance
    return total
