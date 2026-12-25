"""Read a person's stored data into the things the new engine works with.

The data is still stored the old way: bills and income as rows with a "next
date", one-offs and instalments in a second table, and how a card is repaid
as settings on the card. This turns all of it into accounts, plans and
transactions. It changes no money data. (Working out which bill is a card's
repayment can save a link between the two, as the summary does.)

The engine only sees what you have accepted. A change Claude made that you
have not accepted is read as it was before Claude, and a planned payment
Claude added is left out until you accept it.

Some things the old tables hold cannot be carried across yet. Each one is
listed in `left_out`, in plain words, so a comparison can say what it did
not cover. Two losses cannot be seen from the data and so cannot be listed:

- a bill on the 31st that drifted to the 28th before `month_day` was kept
  stays on the 28th;
- pressing Skip on a bill moved its next date on, and nothing records that,
  so the payment that was skipped looks like one that was missed.

Needs the person to be signed in: names and amounts are encrypted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy.orm import Session

from app.engine import things
from app.core.basics import _add_months
from app.models import (
    Account, AccountRole, AuditEntry, CommitmentRule, CommitmentStatus, PlannedItem, Transaction,
)
from app.models.audit import AUDIT_KIND_WRITE
from app.services.analytics.commitments import _normalise_merchant
from app.services.analytics.common import _d, _load, resolve_roles
from app.services.analytics.planned import installment_amount
from app.services.analytics.repayments import card_repayment_rule_ids
from app.services.balance_sign import credit_owed
from app.services.claude_keep import (
    applied_dismissals, before_claude, before_claude_label, claude_rows, held_removed_planned,
)

# How far back to read transactions: enough to see the last payment of
# anything that repeats up to once a year.
DAYS_OF_TRANSACTIONS = 400

TYPE_OF_ROLE = {
    AccountRole.SPENDING: things.CURRENT,
    AccountRole.SAVINGS: things.SAVINGS,
    AccountRole.CREDIT: things.CARD,
}
KIND_BY_HAND = {
    "transfer": things.TRANSFER,
    "card_payment": things.CARD_REPAYMENT,
    "spending": things.PURCHASE,
}


@dataclass
class Read:
    accounts: list[things.Account] = field(default_factory=list)
    plans: list[things.Plan] = field(default_factory=list)
    transactions: list[things.Transaction] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


def read(db: Session, user, today: date) -> Read:
    out = Read()
    rows, settings = _load(db, user)
    roles = resolve_roles(rows, settings)
    kept = {a.id: a for a in rows if roles[a.id] in TYPE_OF_ROLE}
    cards = {a.id for a in kept.values() if roles[a.id] == AccountRole.CREDIT}

    for acc in kept.values():
        setting = settings.get(acc.id)
        out.accounts.append(_account(acc, roles[acc.id], setting, out.left_out))
        if acc.id in cards and setting and (setting.repayment_skipped_through or date.min) >= today:
            out.left_out.append(f"{acc.display_name}: that you skipped its next repayment, so it is still counted")

    rules = _accepted_rules(db, user, out.left_out)
    # A bill that is really a card's repayment is the same money as the
    # repayment worked out from the card, so only the card's is kept.
    card_bills = card_repayment_rule_ids(db, user, rules, today)
    no_salary_marked = not any(r.is_payday for r in rules)
    for rule in rules:
        if rule.id in card_bills:
            out.left_out.append(f"{rule.label}: it is a card's repayment, which is worked out from the card instead")
            continue
        out.plans.append(_plan_from_rule(rule, no_salary_marked))

    transactions = (
        db.query(Transaction)
        .join(Account)
        .filter(
            Account.user_id == user.id,
            Transaction.transaction_date
            >= datetime.combine(today - timedelta(days=DAYS_OF_TRANSACTIONS), time.min, timezone.utc),
        )
        .all()
    )
    for item in _accepted_items(db, user, out.left_out):
        out.plans.append(_plan_from_item(item, _card_of(db, user, item, cards), out.left_out))

    out.transactions = [_transaction(t) for t in transactions if t.account_id in kept]
    return out


def _accepted_rules(db: Session, user, left_out: list[str]) -> list:
    """Bills and income as you accepted them. Where Claude changed one and
    you have not accepted the change, it is read as it was before."""
    rules = db.query(CommitmentRule).filter(CommitmentRule.user_id == user.id).all()
    claude = claude_rows(db, user.id, [r.id for r in rules])
    applied = applied_dismissals(db, user.id) if claude else frozenset()
    out = []
    for rule in rules:
        view = rule
        if rule.id in claude:
            before = before_claude(rule, claude[rule.id], applied)
            label = before_claude_label(rule, claude[rule.id])
            if label != rule.label or any(getattr(rule, f) != v for f, v in vars(before).items()):
                fields = {f: getattr(rule, f) for f in ("id", "direction", "match_key", "account_id", "is_payday",
                                                        "created_at", "skipped_through", "month_day")}
                view = SimpleNamespace(**fields, **vars(before), label=label)
                left_out.append(f"{label}: Claude's change to it, until you accept it")
        if view.status == CommitmentStatus.CONFIRMED.value:
            out.append(view)
    return out


def _accepted_items(db: Session, user, left_out: list[str]) -> list[PlannedItem]:
    """One-offs, instalments and other planned payments, as you accepted
    them: one Claude added is left out until you accept it, and one Claude
    removed still counts until you accept that."""
    items = db.query(PlannedItem).filter(PlannedItem.user_id == user.id, PlannedItem.active.is_(True)).all()
    added_by_claude = {
        row.target_id
        for row in db.query(AuditEntry).filter(
            AuditEntry.user_id == user.id, AuditEntry.kind == AUDIT_KIND_WRITE,
            AuditEntry.target_kind == "planned_event", AuditEntry.tool == "add_planned_event",
            AuditEntry.client_id.is_not(None), AuditEntry.undone_at.is_(None), AuditEntry.kept_at.is_(None),
        )
    }
    out = []
    for item in items:
        if item.id in added_by_claude:
            left_out.append(f"{item.name}: added by Claude, until you accept it")
        else:
            out.append(item)
    return out + held_removed_planned(db, user.id)


def _card_of(db: Session, user, item: PlannedItem, cards: set):
    """The card a purchase in instalments was made on, however long ago."""
    if item.source_transaction_id is None:
        return None
    account = (
        db.query(Transaction.account_id)
        .join(Account)
        .filter(Account.user_id == user.id, Transaction.id == item.source_transaction_id)
        .scalar()
    )
    return account if account in cards else None


def _account(acc: Account, role: AccountRole, setting, left_out: list[str]) -> things.Account:
    if role != AccountRole.CREDIT:
        return things.Account(
            acc.id, acc.display_name, TYPE_OF_ROLE[role], _d(acc.current_balance),
            overdraft=abs(_d(setting.overdraft_limit)) if setting and setting.overdraft_limit else Decimal(0),
        )
    return things.Account(
        acc.id, acc.display_name, things.CARD, credit_owed(acc),
        repayment=_card_repayment(acc, setting, left_out),
    )


def _card_repayment(acc: Account, setting, left_out: list[str]) -> things.CardRepayment | None:
    """How the card is paid off, if the engine can express it: on one day
    of the month, in full or a fixed amount."""
    if setting is None or not (setting.repayment_cadence or setting.repayment_strategy == "scheduled"):
        return None
    strategy = setting.repayment_strategy or "full_balance"
    if setting.repayment_cadence == "monthly":
        day = setting.repayment_day or 1
    elif setting.repayment_cadence == "end_of_month":
        day = 31
    else:
        day = None
    if day is None or strategy not in ("full_balance", "fixed"):
        left_out.append(
            f"{acc.display_name}: its repayments, because it is not paid monthly in full or by a fixed amount"
        )
        return None
    fixed = _d(setting.repayment_fixed_amount) if strategy == "fixed" else None
    return things.CardRepayment(day, setting.pay_from_account_id, fixed if fixed and fixed > 0 else None)


def _repeat(cadence: str | None, interval_days: int | None, interval_months: int | None) -> things.Repeat:
    if cadence == "weekly":
        return things.WEEKLY
    if cadence == "every_n_months":
        return things.Repeat(interval_months or 1, "months")
    if cadence == "custom_days":
        return things.Repeat(interval_days or 30, "days")
    return things.MONTHLY


def _direction(old: str) -> str:
    return things.IN if old == "income" else things.OUT


def _plan_from_rule(rule, no_salary_marked: bool) -> things.Plan:
    repeat = _repeat(rule.cadence, rule.interval_days, rule.interval_months)
    first, earlier = rule.next_date, _earlier_dates(rule, repeat)
    if earlier:
        first = earlier[-1]
    skipped = frozenset(
        d for d in earlier + [rule.next_date] if rule.skipped_through is not None and d <= rule.skipped_through
    )
    income = rule.direction == "income"
    # A bill found in your history has the bank's payee in its key
    # ("expense:netflix"). One you added by hand has only the name you typed.
    payee = _normalise_merchant(rule.match_key.split(":", 1)[-1]) if rule.match_key else None
    return things.Plan(
        id=rule.id, name=rule.label, payee=payee, direction=_direction(rule.direction),
        amount=_d(rule.amount), account=rule.account_id, first_date=first, repeat=repeat,
        # With no income marked as the salary, every income sets payday.
        is_salary=income and (rule.is_payday or no_salary_marked), skipped=skipped,
    )


def _earlier_dates(rule, repeat: things.Repeat) -> list[date]:
    """The plan's dates before its stored next date, newest first, back to
    the day the plan was made. The old row keeps only the next date, so the
    earlier ones are counted back from it."""
    made = rule.created_at.date() if rule.created_at else rule.next_date
    out: list[date] = []
    for n in range(1, 600):
        d = (
            _add_months(rule.next_date, -n * repeat.every, rule.month_day) if repeat.unit == "months"
            else rule.next_date - timedelta(days=n * repeat.every)
        )
        if d < made:
            break
        out.append(d)
    return out


def _plan_from_item(item: PlannedItem, card, left_out: list[str]) -> things.Plan:
    common = dict(
        # Only a name you typed: it says nothing about who will be paid.
        id=item.id, name=item.name, payee=None, direction=_direction(item.direction),
        account=item.account_id, first_date=item.start_date,
    )
    if item.kind == "one_off":
        return things.Plan(amount=_d(item.amount), repeat=None, **common)
    repeat = _repeat(item.cadence, item.interval_days, item.interval_months)
    if item.kind == "installment_plan":
        each = installment_amount(item.total_amount, item.installments or 1, item.apr, item.fee_amount)
        if item.apr or item.fee_amount:
            left_out.append(f"{item.name}: the last instalment's rounding, because it has interest or a fee")
        return things.Plan(
            amount=each, repeat=repeat, times=item.installments or 1,
            total=None if item.apr or item.fee_amount else _d(item.total_amount),
            replaces=item.source_transaction_id, card=card, **common,
        )
    return things.Plan(amount=_d(item.amount), repeat=repeat, end_date=item.end_date, **common)


def _transaction(tx: Transaction) -> things.Transaction:
    out = tx.transaction_type == "debit"
    by_hand = KIND_BY_HAND.get(tx.counts_as_override or "")
    if by_hand == things.PURCHASE and not out:
        by_hand = None
    return things.Transaction(
        id=tx.id, account=tx.account_id, date=tx.transaction_date.date(), amount=abs(_d(tx.amount)),
        direction=things.OUT if out else things.IN,
        payee=_normalise_merchant(tx.merchant_name or tx.description),
        kind=by_hand, kind_by_hand=by_hand is not None, category=tx.category,
        bank_says_transfer=(tx.category or "").strip().lower() in ("transfer", "transfers"),
    )
