"""The kind of each transaction: purchase, bill, income, refund, transfer
or card repayment.

Decided in this order; the first that applies wins.

1. You chose the kind yourself.
2. It is one side of money moving between two of your own accounts: a card
   repayment if one of them is a card, otherwise a transfer.
3. It paid a plan: income if the plan is money in, otherwise a bill. An
   instalment for a purchase is a purchase.
4. The bank calls it a transfer (the other side is somewhere we cannot see).
5. Money out is a purchase.
6. Money in is a refund if it lands on a card, or comes from somewhere you
   have bought from; otherwise it is income.
"""
from __future__ import annotations

from .paid import Settled, same_payee
from .things import (
    BILL, CARD, CARD_REPAYMENT, IN, INCOME, OUT, PURCHASE, REFUND, TRANSFER,
    Account, Id, Plan, Transaction,
)

# The two sides of a move between your accounts can post a day or two apart.
PAIR_DAYS = 2


def own_moves(transactions: list[Transaction], accounts: list[Account]) -> dict[Id, str]:
    """Both sides of money moved between your own accounts, with the kind."""
    cards = {a.id for a in accounts if a.type == CARD}
    found: dict[Id, str] = {}
    money_in = [t for t in transactions if t.direction == IN]
    for out in sorted((t for t in transactions if t.direction == OUT), key=lambda t: t.date):
        other = next(
            (t for t in money_in
             if t.id not in found and t.account != out.account and t.amount == out.amount
             and abs((t.date - out.date).days) <= PAIR_DAYS),
            None,
        )
        if other is not None:
            kind = CARD_REPAYMENT if {out.account, other.account} & cards else TRANSFER
            found[out.id] = found[other.id] = kind
    return found


def decide_kinds(
    transactions: list[Transaction], accounts: list[Account], plans: list[Plan], settled: Settled,
) -> dict[Id, str]:
    plan_by_id = {p.id: p for p in plans}
    cards = {a.id for a in accounts if a.type == CARD}
    moves = own_moves(transactions, accounts)
    bought_from = [t.payee for t in transactions if t.direction == OUT and t.id not in moves]

    def kind(tx: Transaction) -> str:
        if tx.kind_by_hand and tx.kind:
            return tx.kind
        plan = plan_by_id.get(settled.plan_of.get(tx.id))
        if plan is not None and plan.replaces is not None and tx.direction == OUT:
            return PURCHASE  # an instalment, even when it is paid to a card
        if tx.id in moves:
            return moves[tx.id]
        if plan is not None:
            return INCOME if plan.direction == IN else BILL
        if tx.bank_says_transfer:
            return TRANSFER
        if tx.direction == OUT:
            return PURCHASE
        if tx.account in cards or any(same_payee(tx.payee, name) for name in bought_from):
            return REFUND
        return INCOME

    return {tx.id: kind(tx) for tx in transactions}
