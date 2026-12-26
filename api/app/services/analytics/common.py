"""Shared helpers for the analytics package: dates, decimals, account roles."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models import Account, AccountRole, AccountSetting, AccountType

_DEFAULT_ROLE_BY_TYPE = {
    AccountType.TRANSACTION: AccountRole.SPENDING,
    AccountType.SAVINGS: AccountRole.SAVINGS,
    AccountType.CREDIT_CARD: AccountRole.CREDIT,
    # Loans and mortgages are money owed, so they belong in net worth as
    # liabilities rather than being invisible. They only generate scheduled
    # repayments once the user configures one (repayment_events requires an
    # AccountSetting), so defaulting them here can't put a whole mortgage
    # balance into the forecast as a single payment.
    AccountType.LOAN: AccountRole.CREDIT,
    AccountType.MORTGAGE: AccountRole.CREDIT,
}


# Re-exported (the same objects) so existing callers and the test clock are
# unchanged; they live in app.core.basics to keep holdings free of a cycle.
from app.core.basics import _add_months, _d, _today  # noqa: E402,F401


def default_role(account: Account) -> AccountRole:
    """Role to assume when the user hasn't configured the account yet."""
    try:
        atype = AccountType(account.account_type)
    except ValueError:
        return AccountRole.EXCLUDED
    return _DEFAULT_ROLE_BY_TYPE.get(atype, AccountRole.EXCLUDED)


def account_role(account: Account, setting: AccountSetting | None) -> AccountRole:
    """The account's role: the user's setting, else the type default. A
    legacy free-text role (roles weren't validated before T-10-4a) also
    falls back to the type default, so a card stays credit (its debt
    counts) and no read 500s."""
    if setting is not None:
        try:
            return AccountRole(setting.role)
        except ValueError:
            pass
    return default_role(account)


def resolve_roles(
    accounts: list[Account], settings: dict,
) -> dict:
    """Map account_id -> AccountRole, using settings then type defaults."""
    return {acc.id: account_role(acc, settings.get(acc.id)) for acc in accounts}


def _load(db: Session, user):
    accounts = db.query(Account).filter(Account.user_id == user.id).all()
    settings = {
        s.account_id: s
        for s in db.query(AccountSetting).filter(AccountSetting.user_id == user.id).all()
    }
    return accounts, settings


# --- transfers and card settlements ------------------------------------------ #
# Lives here rather than in spending.py because commitment detection needs it
# too, and spending.py already imports from commitments.py (a cycle otherwise).

# Descriptions that indicate a transfer to settle a credit card (not new spend).
CARD_PAYMENT_INDICATORS = (
    # "american exp", not "american express": banks truncate the descriptor to
    # fit a reference, so a real Amex settlement arrives as
    # "AMERICAN EXP 3773 PB945227708021965 FT" and the full word never matches.
    # The prefix still covers the untruncated form.
    "american exp", "amex", "monzo flex", "barclaycard",
    # No bare "card payment": UK banks describe every debit-card purchase as
    # "CARD PAYMENT TO <MERCHANT> ON <DATE>", so it matched ordinary spending.
    # A settlement names the card ("credit card payment" still matches).
    "credit card", "cc payment",
)


def is_card_payment_descriptor(tx) -> bool:
    """True if the description or merchant names a credit-card settlement.

    Text only: callers decide whether the account role, direction and the
    user's counts_as_override make it a settlement. The one place the
    indicators are matched, so every consumer agrees.
    """
    text = f"{tx.description or ''} {tx.merchant_name or ''}".lower()
    return any(ind in text for ind in CARD_PAYMENT_INDICATORS)


_TRANSFER_WINDOW = timedelta(days=3)
_TRANSFER_TOLERANCE = Decimal("0.01")


def detect_internal_transfers(txns: list) -> set:
    """IDs of debit/credit pairs that look like money moving between own
    accounts: different accounts, amounts at most a penny apart, less than
    three days apart.

    Compares only legs of matching amounts, never every pair, so the cost
    follows the number of transactions, not how many share a few days."""
    debits: dict[Decimal, list] = defaultdict(list)
    credits: dict[Decimal, list] = defaultdict(list)
    for t in sorted(txns, key=lambda t: t.transaction_date):
        if t.transaction_type == "debit":
            side = debits
        elif t.transaction_type == "credit":
            side = credits
        else:
            continue
        side[_d(t.amount)].append((t.transaction_date, t.account_id, t.id))

    excluded: set = set()
    credit_amounts = sorted(credits)
    for amount, paid in debits.items():
        first = bisect_left(credit_amounts, amount - _TRANSFER_TOLERANCE)
        last = bisect_right(credit_amounts, amount + _TRANSFER_TOLERANCE)
        for credit_amount in credit_amounts[first:last]:
            received = credits[credit_amount]
            excluded.update(_legs_with_a_partner(paid, received))
            excluded.update(_legs_with_a_partner(received, paid))
    return excluded


def _legs_with_a_partner(legs: list, others: list) -> list:
    """IDs of the `legs` with one of `others` in the window on another
    account. Both are (date, account, id) in date order; one pass over each."""
    # Where the account next changes after each of `others`, so a run on the
    # leg's own account is skipped in one step.
    end = len(others)
    next_account = [end] * end
    for i in range(end - 2, -1, -1):
        next_account[i] = next_account[i + 1] if others[i][1] == others[i + 1][1] else i + 1

    found = []
    start = 0
    for when, account, leg_id in legs:
        while start < end and when - others[start][0] >= _TRANSFER_WINDOW:
            start += 1
        if start == end:
            break
        partner = next_account[start] if others[start][1] == account else start
        if partner < end and others[partner][0] - when < _TRANSFER_WINDOW:
            found.append(leg_id)
    return found


def is_card_settlement(tx, role: AccountRole | None) -> bool:
    """True if this transaction is paying a credit card off, either leg.

    Card settlements are already modelled as repayment events (derived from the
    card's balance and repayment settings), so counting them anywhere else —
    as spending, or as a detected commitment — double-counts the same money.
    """
    if role == AccountRole.CREDIT and tx.transaction_type == "credit":
        return True  # money arriving to settle the card
    if role != AccountRole.CREDIT and tx.transaction_type == "debit":
        return is_card_payment_descriptor(tx)
    return False
