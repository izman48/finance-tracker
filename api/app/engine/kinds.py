"""The kind of each transaction: purchase, bill, income, refund, transfer
or card repayment.

Decided in this order; the first that applies wins.

1. You chose the kind yourself.
2. It is an instalment for a purchase: a purchase.
3. It is one side of money moving between two of your own accounts: a card
   repayment if one of them is a card, otherwise a transfer.
4. It paid a plan: income if the plan is money in, otherwise a bill.
5. The bank calls it a transfer (the other side is somewhere we cannot see).
6. Money out is a purchase.
7. Money in is a refund if it lands on a card, or comes from somewhere you
   have bought from; otherwise it is income.

Two transactions of the same amount, out of one of your accounts and into
another within two days, are a move between them only if something else
says so: the bank calls one of them a transfer, or one names the other
account. Paying a card counts too when the money arriving on the card reads
as a repayment ("PAYMENT RECEIVED") rather than a shop's refund. Money in
that paid a plan (your salary) is never one side of a move.

A kind is decided again whenever something it depends on changes: the other
side of a move arrives, a link to a plan is made or removed. Only a kind you
chose yourself never changes.
"""
from __future__ import annotations

from dataclasses import replace

from .paid import Settled, _words, same_payee, shares_a_word
from .things import (
    BILL, CARD, CARD_REPAYMENT, IN, INCOME, OUT, PURCHASE, REFUND, TRANSFER,
    Account, Id, Plan, Transaction,
)

# The two sides of a move between your accounts can post a day or two apart.
PAIR_DAYS = 2
# Words a card shows when a repayment arrives on it.
REPAYMENT_WORDS = frozenset({"PAYMENT", "THANK", "RECEIVED", "DIRECT", "DEBIT"})


def own_moves(
    transactions: list[Transaction], accounts: list[Account], settled: Settled | None = None,
) -> dict[Id, str]:
    """Both sides of money moved between your own accounts, with the kind."""
    cards = {a.id for a in accounts if a.type == CARD}
    names = {a.id: a.name for a in accounts}
    paid_a_plan = set(settled.plan_of) if settled else set()
    found: dict[Id, str] = {}
    money_in = [t for t in transactions if t.direction == IN and t.id not in paid_a_plan]

    def said_so(out: Transaction, into: Transaction) -> bool:
        return (
            (into.account in cards and bool(set(_words(into.payee)) & REPAYMENT_WORDS))
            or out.bank_says_transfer or into.bank_says_transfer
            or shares_a_word(out.payee, names.get(into.account))
            or shares_a_word(into.payee, names.get(out.account))
        )

    for out in sorted((t for t in transactions if t.direction == OUT), key=lambda t: t.date):
        other = next(
            (t for t in money_in
             if t.id not in found and t.account != out.account and t.amount == out.amount
             and abs((t.date - out.date).days) <= PAIR_DAYS and said_so(out, t)),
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
    moves = own_moves(transactions, accounts, settled)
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


def decided(
    transactions: list[Transaction], accounts: list[Account], plans: list[Plan], settled: Settled,
) -> list[Transaction]:
    """The transactions with their kind and the plan they paid filled in,
    ready for the totals."""
    kinds = decide_kinds(transactions, accounts, plans, settled)
    return [replace(t, kind=kinds[t.id], plan=settled.plan_of.get(t.id)) for t in transactions]
