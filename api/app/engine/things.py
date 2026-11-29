"""The things the engine works with."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Hashable

Id = Hashable

# Which way money goes.
IN, OUT = "in", "out"

# Types of account.
CURRENT, SAVINGS, CARD = "current", "savings", "card"

# Kinds of transaction. Each transaction has exactly one.
PURCHASE = "purchase"
BILL = "bill"
INCOME = "income"
REFUND = "refund"
TRANSFER = "transfer"
CARD_REPAYMENT = "card repayment"


@dataclass(frozen=True)
class CardRepayment:
    """How a card is paid off: on which day of the month, from which
    account, and how much (None means all of what it owes)."""

    day: int
    from_account: Id
    amount: Decimal | None = None


@dataclass(frozen=True)
class Account:
    id: Id
    name: str
    type: str
    # Money held. For a card, the money owed.
    balance: Decimal
    # An overdraft is not money you have, so no figure here counts it.
    overdraft: Decimal = Decimal(0)
    repayment: CardRepayment | None = None


@dataclass(frozen=True)
class Repeat:
    every: int
    unit: str  # "days" or "months"


WEEKLY = Repeat(7, "days")
MONTHLY = Repeat(1, "months")


@dataclass(frozen=True)
class Plan:
    """Money you expect to move: rent, salary, a one-off, instalments."""

    id: Id
    name: str
    # The name the bank shows, used to recognise its payments. None when the
    # plan only has a name you typed ("Car service"), which says nothing
    # about who will be paid.
    payee: str | None
    direction: str
    amount: Decimal  # each payment
    account: Id | None
    first_date: date
    repeat: Repeat | None = None  # None: it happens once
    times: int | None = None  # None: until it is stopped
    end_date: date | None = None
    # Instalments: the whole amount agreed. The last payment takes whatever
    # the equal payments leave over, so the total is exact.
    total: Decimal | None = None
    is_salary: bool = False
    skipped: frozenset[date] = frozenset()
    category: str | None = None
    # Instalments for a purchase: the purchase they replace, and the card it
    # was made on (if any), so the card does not ask for the money as well.
    replaces: Id | None = None
    card: Id | None = None


@dataclass(frozen=True)
class Transaction:
    id: Id
    account: Id
    date: date
    amount: Decimal  # always positive; `direction` says which way
    direction: str
    payee: str
    kind: str | None = None
    kind_by_hand: bool = False  # you chose the kind; it is never changed
    plan: Id | None = None  # the plan this transaction paid
    plan_by_hand: bool = False  # you made the link; it is never changed
    not_plans: frozenset = frozenset()  # plans you said this did not pay
    category: str | None = None
    bank_says_transfer: bool = False


@dataclass(frozen=True)
class ExpectedPayment:
    """One date and one amount from a plan, or from a card's repayment."""

    name: str
    direction: str
    amount: Decimal
    date: date
    account: Id | None
    plan: Id | None = None  # None for a card repayment
    paid_by: Id | None = None  # the transaction that paid it
    skipped: bool = False
    is_salary: bool = False
    once: bool = False  # from a plan that happens only once
