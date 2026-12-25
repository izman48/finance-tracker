"""Recurring commitments: detection, match keys, paydays, and transaction conversion."""
from __future__ import annotations

import re
import statistics
import uuid as _uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models import (
    Account,
    AccountRole,
    CommitmentDirection,
    CommitmentCadence,
    CommitmentRule,
    CommitmentSource,
    CommitmentStatus,
    PlannedItem,
    PlannedKind,
    Transaction,
)

from app.services.linked_commitments import check as check_linked, linked_commitment_ids

from .cadence import _cadence_from_interval, _step, commitment_occurrences, index_on_or_after, nth_date, occurrences_between
from .card_links import link_card_commitments
from .common import _d, _load, _today, detect_internal_transfers, is_card_settlement, resolve_roles

# Detection thresholds (mirrors the frontend Bills heuristic).
_MIN_OCCURRENCES = 3
_MAX_INTERVAL_CV = 0.30  # std-dev must be < 30% of the mean interval

# Tokens that vary between otherwise-identical payments, so they must not be
# part of the grouping key. Banks rarely populate merchant_name for direct
# debits and standing orders, so we fall back to the description — which often
# carries a per-payment reference ("LOAN PAYMENT REF 4471"). Left in, every
# month lands in its own group of one and never reaches _MIN_OCCURRENCES, so a
# perfectly regular loan or bill is invisible to detection.
_DIGIT_RUN = re.compile(r"^\d{3,}$")                       # 4471, 0123456
_DATE_TOKEN = re.compile(r"^\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?$")  # 12/07, 12-07-25
# A long digit run *inside* an otherwise alphanumeric token is a mandate or
# account reference, not part of the name: "Q42181371737681503" (EE),
# "UUID-12331371342" (Ikano), "A1539913" (CommunityFibre). Six is the
# threshold that keeps real names whose digits are short — "O2", "MONZO123",
# "1606LANDMARKE" — while catching every reference format we've seen.
_REFERENCE_RUN = re.compile(r"\d{6,}")


# A bank's card-payment date phrase ("NETFLIX ON 30 SEP BCC"): it changes
# every month and is never part of a name. Only a day and a month name after
# ON count, so "SHOP ON 12 MAIN ST" keeps its address.
_ON_DATE_PHRASE = re.compile(r"\bON \d{1,2} (JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\b")
# PayPal glues a per-payment reference onto the merchant with a second "*"
# ("PAYPAL *SPOTIFY*P12A3B4"); it changes every month (T-10-9). Only that
# glued reference is dropped: the merchant after "PAYPAL *" always stays,
# digits and all, so "PAYPAL *O2 UK" and "PAYPAL *7DIGITAL UK" never merge.
_PAYPAL_GLUED_REF = re.compile(r"(PAYPAL \*[^*]+?)\*\S+")
# The same reference as it survives in a key stored before T-10-9, where the
# "*" was already gone: the last word of "paypal spotify p12a3b4", seven
# characters starting with P and holding at least two digits.
_STORED_PAYPAL_REF = re.compile(r"^(paypal .+) p(?=(?:[a-z]*\d){2})[a-z0-9]{6}$")
# How a UK bank says the money moved, appended after the payee (T-25-1):
# standing order, faster payment, direct debit, bank giro credit, card
# payment. It changes when the payment method does (rent set up from an
# "... FT" payment, then paid "... STO"), so it is never part of the name.
# Only trailing words are dropped, longest phrase first, and never the last
# word left: "DD SHOP" and a payee called "SO" keep their names.
_PAYMENT_TYPE_SUFFIXES = tuple(phrase.split() for phrase in (
    "FIRST DDR PAYMENT", "FIRST PAYMENT", "STO", "FT", "DDR", "BGC", "CPM", "SO", "DD",
))


def _normalise_merchant(raw: str | None) -> str:
    """Collapse a bank description to a key that's stable across payments.

    Conservative: pure digit runs, dates, and alphanumeric tokens carrying a
    long digit run are dropped. Short mixed alphanumerics are left alone,
    because stripping those would eat real merchant names ("O2", "MONZO123")
    and over-merge unrelated payments. Exceptions: PayPal's glued reference
    and the bank's "ON dd MON" date phrase (T-10-9), and a trailing payment
    type such as STO, FT or DDR (T-25-1), are dropped.
    """
    upper = _PAYPAL_GLUED_REF.sub(r"\1", (raw or "").upper())
    text = _ON_DATE_PHRASE.sub(" ", re.sub(r"[^A-Z0-9/\- ]+", " ", upper))
    tokens = [
        t for t in text.split()
        if not _DIGIT_RUN.match(t)
        and not _DATE_TOKEN.match(t)
        and not _REFERENCE_RUN.search(t)
    ]
    tokens = _drop_payment_type_suffixes(tokens)
    # Fall back to the raw text if normalising left nothing (e.g. "123456").
    return " ".join(tokens).strip() or (raw or "").strip().upper()


def _drop_payment_type_suffixes(tokens: list[str]) -> list[str]:
    dropped = True
    while dropped:
        dropped = False
        for phrase in _PAYMENT_TYPE_SUFFIXES:
            if len(tokens) > len(phrase) and tokens[-len(phrase):] == phrase:
                tokens = tokens[:-len(phrase)]
                dropped = True
                break
    return tokens


def _match_key(direction: str, merchant: str) -> str:
    # Normalised, so the same real-world payment keys identically however its
    # reference varies. For merchants without digits this is byte-identical to
    # the old `merchant.strip().lower()`, so existing stored keys still match.
    return f"{direction}:{_normalise_merchant(merchant).lower()}"


def merchant_match_key(direction: str, merchant: str | None) -> str | None:
    """Public: match key for a user-supplied merchant/description, or None if blank.

    Lets a manually-added commitment be tied to the real transactions it should
    exclude, using the same keying as auto-detection.
    """
    if not merchant or not merchant.strip():
        return None
    return _match_key(direction, merchant)


def rule_match_keys(rule: CommitmentRule) -> set[str]:
    """Every key a rule answers to: its stored key, that key re-normalised
    with today's rules, and the key its label derives.

    A manual rule's stored key is the user's own text (or one payment's
    description) and is never rewritten, so after a normalisation change it
    can go stale. Re-normalising it, healing a PayPal reference stored before
    T-10-9 ("paypal spotify p12a3b4" also answers to "paypal spotify"), and
    deriving from the label keep it matching its payments and suppressing
    re-detection, without touching what was stored.
    """
    keys = {_match_key(rule.direction, rule.label)} if rule.label else set()
    if rule.match_key:
        keys.add(rule.match_key)
        direction, _, merchant = rule.match_key.partition(":")
        if merchant:
            keys.add(_match_key(direction, merchant))
            stored_ref = _STORED_PAYPAL_REF.match(merchant)
            if stored_ref:
                keys.add(f"{direction}:{stored_ref.group(1)}")
    return keys


def transaction_match_key(tx: Transaction) -> str:
    """The key a transaction would group under in recurring detection."""
    direction = (
        CommitmentDirection.INCOME.value
        if tx.transaction_type == "credit"
        else CommitmentDirection.EXPENSE.value
    )
    return _match_key(direction, (tx.merchant_name or tx.description or "Unknown").strip())


AMOUNT_TOLERANCE_SHARE = Decimal("0.25")
AMOUNT_TOLERANCE_FLOOR = Decimal("5")


def amount_matches(tx_amount: Decimal, commitment_amount: Decimal) -> bool:
    """Within max(25%, GBP 5) of the commitment's amount (owner, 2026-11-02):
    wide enough for price rises, narrow enough that a one-off purchase under
    the same descriptor is not taken for the subscription."""
    expected = abs(commitment_amount)
    allowed = max(expected * AMOUNT_TOLERANCE_SHARE, AMOUNT_TOLERANCE_FLOOR)
    return abs(abs(tx_amount) - expected) <= allowed


@dataclass(frozen=True)
class CommitmentMatcher:
    """Which commitment, if any, a transaction pays (T-19-1, T-25-1): its key
    must be one of the rule's keys (`rule_match_keys`) and its amount near
    the rule's. The one matcher for budgets, Spending, Plan and the
    transactions list.

    `by_key` maps a key to (rule, amount) pairs; amount None means the rule
    matches on its key alone: rules with no amount, and rules linked to a
    holding or loan, whose extra payments (an overpayment, a lump sum) move
    money into the holding and are not spending either.
    """
    by_key: dict[str, tuple[tuple[object, Decimal | None], ...]]

    def matches(self, tx: Transaction) -> bool:
        return self.rule_for(tx) is not None

    def rule_for(self, tx: Transaction):
        """The rule this transaction pays, or None. A key-only rule on its
        key wins (the safe side: the payment stays out of spending), then
        the rule whose amount is closest."""
        candidates = self.by_key.get(transaction_match_key(tx), ())
        key_only = next((rule for rule, amount in candidates if amount is None), None)
        if key_only is not None:
            return key_only
        paid = abs(_d(tx.amount))
        near = [(abs(paid - amount), rule) for rule, amount in candidates if amount_matches(paid, amount)]
        return min(near, key=lambda n: n[0])[1] if near else None


NO_COMMITMENTS = CommitmentMatcher({})


def build_commitment_matcher(rules, linked_ids: set) -> CommitmentMatcher:
    """Detected rules carry the key they were grouped under; manual ones also
    answer to their label, which catches commitments added from a transaction."""
    by_key: dict[str, list[tuple[object, Decimal | None]]] = defaultdict(list)
    for rule in rules:
        amount = _d(rule.amount)
        expected = None if rule.id in linked_ids or amount == 0 else amount
        for key in rule_match_keys(rule):
            by_key[key].append((rule, expected))
    return CommitmentMatcher({k: tuple(v) for k, v in by_key.items()})


def commitment_matcher(db: Session, user, rules=None) -> CommitmentMatcher:
    """The matcher for `rules` (default: every confirmed commitment), built
    once per request."""
    if rules is None:
        rules = (
            db.query(CommitmentRule)
            .filter(
                CommitmentRule.user_id == user.id,
                CommitmentRule.status == CommitmentStatus.CONFIRMED.value,
            )
            .all()
        )
    return build_commitment_matcher(rules, linked_commitment_ids(db, user.id))


def detect_recurring(db: Session, user) -> list[dict]:
    """Detect recurring income (credits) and expenses (debits) from history."""
    txns = (
        db.query(Transaction)
        .join(Account)
        .filter(Account.user_id == user.id)
        .all()
    )

    accounts, settings = _load(db, user)
    roles = resolve_roles(accounts, settings)
    transfers = detect_internal_transfers(txns)
    from app.services.repayment_marks import marked_credit_ids
    paid_back = marked_credit_ids(db, user.id)

    groups: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
    for tx in txns:
        role = roles.get(tx.account_id)
        # Accounts held out of the cashflow picture shouldn't generate
        # commitments — including the loan/mortgage accounts that default to
        # excluded, whose incoming payments would otherwise read as income.
        if role == AccountRole.EXCLUDED:
            continue
        # Card settlements are already modelled as repayment events, derived
        # from the card's balance and schedule; detecting them here as well
        # would count the same money twice in safe-to-spend and the forecast.
        if is_card_settlement(tx, role):
            continue
        # Only the *receiving* leg of a transfer between your own accounts is
        # dropped — that isn't income. The paying leg is kept deliberately: a
        # standing order into savings is still a real monthly outflow, and the
        # forecast overstates your balance if it doesn't know about it.
        if tx.transaction_type == "credit" and tx.id in transfers:
            continue
        # A credit marked as paid back is a repayment, never income (T-03-3).
        if tx.transaction_type == "credit" and tx.id in paid_back:
            continue
        direction = (
            CommitmentDirection.INCOME.value
            if tx.transaction_type == "credit"
            else CommitmentDirection.EXPENSE.value
        )
        raw = (tx.merchant_name or tx.description or "Unknown").strip()
        groups[(direction, _normalise_merchant(raw))].append(tx)

    candidates: list[dict] = []
    for (direction, merchant), group in groups.items():
        if len(group) < _MIN_OCCURRENCES:
            continue
        group.sort(key=lambda t: t.transaction_date)
        intervals = [
            (group[i].transaction_date - group[i - 1].transaction_date).days
            for i in range(1, len(group))
        ]
        intervals = [iv for iv in intervals if iv > 0]
        if len(intervals) < 2:
            continue
        mean = statistics.mean(intervals)
        if mean <= 0:
            continue
        stdev = statistics.pstdev(intervals)
        if stdev > mean * _MAX_INTERVAL_CV:
            continue  # not consistent enough to be "recurring"

        avg_amount = sum((_d(t.amount) for t in group), Decimal(0)) / len(group)
        last_date = group[-1].transaction_date.date()
        cadence, interval_days, interval_months = _cadence_from_interval(mean)

        # If the next expected occurrence is well overdue, the pattern has
        # probably stopped (cancelled sub, ended salary) — don't suggest it.
        today = _today()
        if (today - last_date).days > mean * 2 + 7:
            continue

        # Otherwise surface the first occurrence that is still ahead of us.
        next_date = _first_after(last_date, cadence, interval_days, interval_months, today - timedelta(days=1))

        # Label from the real descriptions, not the normalised key — the key is
        # an internal grouping artefact and reads badly ("LOAN PAYMENT REF").
        display = Counter(
            (t.merchant_name or t.description or "Unknown").strip() for t in group
        ).most_common(1)[0][0]

        candidates.append(
            {
                "direction": direction,
                "label": display,
                "amount": avg_amount.quantize(Decimal("0.01")),
                "cadence": cadence,
                "interval_days": interval_days,
                "interval_months": interval_months,
                "next_date": next_date,
                "month_day": last_date.day,
                "match_key": _match_key(direction, merchant),
            }
        )
    return candidates


def commitment_from_transaction(db: Session, user, transaction_id: str, cadence: str = "monthly"):
    """Create (or confirm) a recurring commitment derived from a transaction.

    Uses the same match_key as auto-detection so it dedupes with any suggestion
    for the same merchant rather than creating a duplicate.
    """
    try:
        tid = transaction_id if isinstance(transaction_id, _uuid.UUID) else _uuid.UUID(str(transaction_id))
    except (ValueError, AttributeError):
        return None
    tx = (
        db.query(Transaction)
        .join(Account)
        .filter(Transaction.id == tid, Account.user_id == user.id)
        .first()
    )
    if not tx:
        return None

    direction = (
        CommitmentDirection.INCOME.value
        if tx.transaction_type == "credit"
        else CommitmentDirection.EXPENSE.value
    )
    label = (tx.merchant_name or tx.description or "Recurring").strip()
    # "yearly" is an alias clients may send — stored as every-12-months.
    if cadence == "yearly":
        cadence = CommitmentCadence.EVERY_N_MONTHS.value
        interval_months = 12
    else:
        interval_months = 3 if cadence == CommitmentCadence.EVERY_N_MONTHS.value else None

    # Next occurrence: step from the transaction date forward until it's in the future.
    paid_on = tx.transaction_date.date()
    d = paid_on if paid_on > _today() else _first_after(paid_on, cadence, None, interval_months, _today())

    key = _match_key(direction, label)
    # match_key is encrypted at rest — dedupe against the user's rules in Python.
    same_key = [
        r for r in db.query(CommitmentRule).filter(CommitmentRule.user_id == user.id)
        if key in rule_match_keys(r)
    ]
    for r in same_key:
        # A loan's repayment changes only through the loan (T-10-8).
        check_linked(db, user.id, r.id, {"amount", "cadence", "status"})
    # A confirmed rule is this payment's only if the amount is close too (sec
    # on #308): a GBP 40 payment to the letting agent never rewrites the rent.
    rule = next(
        (r for r in same_key
         if r.status != CommitmentStatus.CONFIRMED.value or amount_matches(_d(tx.amount), _d(r.amount))),
        None,
    )
    if rule:
        rule.status = CommitmentStatus.CONFIRMED.value
        rule.amount = _d(tx.amount)
        rule.cadence = cadence
        rule.interval_months = interval_months
    else:
        rule = CommitmentRule(
            user_id=user.id,
            direction=direction,
            label=label,
            amount=_d(tx.amount),
            cadence=cadence,
            interval_months=interval_months,
            source=CommitmentSource.MANUAL.value,
            status=CommitmentStatus.CONFIRMED.value,
            match_key=key,
        )
        db.add(rule)
    rule.move_to(d, paid_on.day)
    db.commit()
    db.refresh(rule)
    return rule


def convert_transaction_to_plan(
    db: Session, user, transaction_id: str, months: int, monthly_amount, start_date: date
):
    """Convert a purchase into a payment plan: pay `monthly_amount` for `months`.

    The original transaction is linked so spending drops the lump (the installments
    show in the forecast instead). Re-converting the same transaction updates the
    existing plan rather than duplicating it.
    """
    try:
        tid = transaction_id if isinstance(transaction_id, _uuid.UUID) else _uuid.UUID(str(transaction_id))
    except (ValueError, AttributeError):
        return None
    tx = (
        db.query(Transaction)
        .join(Account)
        .filter(Transaction.id == tid, Account.user_id == user.id)
        .first()
    )
    if not tx:
        return None

    months = max(1, int(months))
    monthly = _d(monthly_amount)
    total = (monthly * months).quantize(Decimal("0.01"))
    name = (tx.merchant_name or tx.description or "Payment plan").strip()

    item = (
        db.query(PlannedItem)
        # A plan the user deleted stays deleted (T-12-9b): planning the
        # purchase again makes a fresh item.
        .filter(PlannedItem.user_id == user.id, PlannedItem.source_transaction_id == tx.id,
                PlannedItem.deleted_at.is_(None))
        .first()
    )
    if item:
        item.name = name
        item.kind = PlannedKind.INSTALLMENT_PLAN.value
        item.direction = CommitmentDirection.EXPENSE.value
        item.start_date = start_date
        item.total_amount = total
        item.installments = months
        item.cadence = "monthly"
        item.account_id = tx.account_id
        item.active = True
    else:
        item = PlannedItem(
            user_id=user.id,
            name=name,
            direction=CommitmentDirection.EXPENSE.value,
            kind=PlannedKind.INSTALLMENT_PLAN.value,
            start_date=start_date,
            total_amount=total,
            installments=months,
            cadence="monthly",
            account_id=tx.account_id,
            source_transaction_id=tx.id,
        )
        db.add(item)
    db.commit()
    db.refresh(item)
    return item


def sync_suggestions(db: Session, user) -> None:
    """Persist newly-detected commitments as `suggested`, without touching ones
    the user has already confirmed or dismissed."""
    existing_rules = db.query(CommitmentRule).filter(CommitmentRule.user_id == user.id).all()

    # Re-key detected rules whose match_key predates a change in how merchants
    # are normalised. match_key is DEK-encrypted, so this can't be a SQL data
    # migration — it heals here, where the user's key is in scope. Without it a
    # stale key stops matching its transactions (they'd leak back into spending)
    # and stops suppressing re-detection (the same commitment gets suggested
    # again as a duplicate). Only DETECTED rules: their key has always been
    # derived from the label, whereas a manual rule's key is the user's own
    # merchant text and is not ours to rewrite.
    for rule in existing_rules:
        if rule.source != CommitmentSource.DETECTED.value or not rule.match_key:
            continue
        expected = _match_key(rule.direction, rule.label or "")
        if rule.match_key != expected:
            rule.match_key = expected

    # Dedupe on every key a rule answers to (stored, re-normalised, label):
    # a manual rule's stored key is never rewritten above, so after a
    # normalisation change it can go stale, and a stale key alone would let
    # detection re-add the very commitment the user already has.
    existing_keys: set[str] = set()
    for rule in existing_rules:
        existing_keys |= rule_match_keys(rule)

    # Maintenance: advance stale next_dates so the review list never shows a
    # "next" occurrence in the past. (Forecasting already rolls forward the
    # same way in commitment_occurrences; this just persists it for display.)
    today = _today()
    for rule in existing_rules:
        if rule.next_date and rule.next_date < today:
            _move_on(rule, index_on_or_after(rule, today))

    # A liability's linked repayment is often a new bill named after the
    # lender, so its bank payments don't share its key. Never suggest them
    # again: an expense with the same amount and cadence as a linked
    # commitment is that repayment (T-10-8).
    linked = linked_commitment_ids(db, user.id)
    repayments = [r for r in existing_rules if r.id in linked]

    for cand in detect_recurring(db, user):
        if cand["match_key"] in existing_keys:
            continue
        if cand["direction"] == CommitmentDirection.EXPENSE.value and any(
            _is_repayment(cand, r) for r in repayments
        ):
            continue
        rule = CommitmentRule(
            user_id=user.id,
            direction=cand["direction"],
            label=cand["label"],
            amount=cand["amount"],
            cadence=cand["cadence"],
            interval_days=cand["interval_days"],
            interval_months=cand["interval_months"],
            source=CommitmentSource.DETECTED.value,
            status=CommitmentStatus.SUGGESTED.value,
            match_key=cand["match_key"],
        )
        rule.move_to(cand["next_date"], cand["month_day"])
        db.add(rule)
    db.commit()
    # Same self-heal pattern as match_key above: card links need the user's key.
    link_card_commitments(db, user)


# How far a detected payment's date may sit from a linked repayment's own
# payment date and still be that repayment (sec on #183): an unrelated bill
# of the same amount on another day must still be suggested.
_REPAYMENT_DAY_TOLERANCE = 3


def _is_repayment(cand: dict, rule: CommitmentRule) -> bool:
    """A detected candidate is a linked loan repayment's own payments: same
    amount and cadence, and its next date within a few days of the
    repayment's."""
    same_terms = (cand["amount"], cand["cadence"], cand["interval_days"], cand["interval_months"]) == (
        _d(rule.amount), rule.cadence, rule.interval_days, rule.interval_months,
    )
    if not same_terms:
        return False
    # Dates before its next one too: a payment skipped because it was made
    # early is still this loan's.
    for d in occurrences_between(rule, cand["next_date"] - timedelta(days=40), cand["next_date"] + timedelta(days=40)):
        if abs((d - cand["next_date"]).days) <= _REPAYMENT_DAY_TOLERANCE:
            return True
    return False


def _first_after(d: date, cadence: str, interval_days: int | None, interval_months: int | None, day: date) -> date:
    """The first payment after both `d` and `day`, counted from `d`."""
    n = 1
    while _step(d, cadence, interval_days, interval_months, n) <= day:
        n += 1
    return _step(d, cadence, interval_days, interval_months, n)


def _move_on(rule: CommitmentRule, payments: int) -> None:
    """Move the stored next date on, remembering the day it is set for when
    a short month cuts it (the 31st is back after 28 February)."""
    rule.move_to(nth_date(rule, payments), max(rule.next_date.day, rule.month_day or 0))


def skip_commitment(db: Session, user, commitment_id):
    """Skip the next occurrence of a commitment (income or expense) — e.g. it was
    paid early. Advances next_date by one cadence step so this occurrence drops
    out of safe-to-spend, the forecast and coming-up, then resumes normally.
    Returns the updated rule, or None if not found.
    """
    try:
        cid = commitment_id if isinstance(commitment_id, _uuid.UUID) else _uuid.UUID(str(commitment_id))
    except (ValueError, AttributeError):
        return None
    rule = (
        db.query(CommitmentRule)
        .filter(CommitmentRule.id == cid, CommitmentRule.user_id == user.id)
        .first()
    )
    if not rule or not rule.next_date:
        return None
    from .late_income import late_incomes

    late = late_incomes(db, user, _today()).get(rule.id)
    if late is not None:
        # A late income: Skip settles the missed payment (T-08-23). Moving
        # next_date on would drop the next real one instead. It is never
        # cleared: only expected dates on or before it are settled, so the
        # next missed payment is flagged as usual.
        rule.skipped_through = late.expected_date
    else:
        _move_on(rule, 1)
    db.commit()
    db.refresh(rule)
    return rule


def _payday_incomes(db: Session, user) -> list[CommitmentRule]:
    """Confirmed income rules that define payday.

    With several income streams the nearest credit (a freelance invoice, bank
    interest) isn't payday. If the user has flagged which income is their payday
    (is_payday), only those count; otherwise every confirmed income does, as
    before. This is what safe-to-spend, the forecast and the since-payday window
    all key off.
    """
    incomes = (
        db.query(CommitmentRule)
        .filter(
            CommitmentRule.user_id == user.id,
            CommitmentRule.direction == CommitmentDirection.INCOME.value,
            CommitmentRule.status == CommitmentStatus.CONFIRMED.value,
        )
        .all()
    )
    flagged = [r for r in incomes if r.is_payday]
    return flagged or incomes


def next_payday(db: Session, user, from_date: date) -> date | None:
    """Next payday income date on/after from_date."""
    return _first_payday(_payday_incomes(db, user), from_date)


def payday_dates(db: Session, user, start: date, end: date) -> list[date]:
    """Every payday income date in [start, end], sorted, from one read of the
    payday commitments (budget cycles over a long horizon, eng-a on #170)."""
    return sorted({occ for r in _payday_incomes(db, user) for occ in commitment_occurrences(r, start, end)})


def _first_payday(incomes, from_date: date) -> date | None:
    dates = [occ for r in incomes for occ in commitment_occurrences(r, from_date, from_date + timedelta(days=400))]
    return min(dates) if dates else None


def committed_window_end(db: Session, user, today: date, start: date | None = None) -> date:
    """Where safe-to-spend's committed window ends: next payday, or 30 days.

    While Claude has changed an income and the user hasn't kept the change,
    the window ends at the *later* of payday now and payday as it was before
    Claude (T-08-21, sec): moving the salary closer, changing its cadence,
    confirming a nearer income or dismissing the payday one must never cut
    bills out of the window and so raise safe-to-spend.

    `start` is the first day a payday may fall on (default today); the
    forecast passes tomorrow, since its window opens after today.
    """
    from app.services.claude_keep import pre_claude_payday_incomes

    start = start or today
    fallback = today + timedelta(days=30)
    now = next_payday(db, user, start) or fallback
    before = _first_payday(pre_claude_payday_incomes(db, user), start) or fallback
    return max(now, before)


def held_payday_dates(db: Session, user, start: date, end: date) -> tuple[list[date], list[date]]:
    """Payday dates in [start, end] now and as they were before Claude's
    pending income changes, each sorted. A cycle ends at the later of the
    next one from each list (T-12-9d, sec-1 on #238)."""
    from app.services.claude_keep import pre_claude_payday_incomes

    def dates(incomes) -> list[date]:
        return sorted({occ for r in incomes for occ in commitment_occurrences(r, start, end)})
    return dates(_payday_incomes(db, user)), dates(pre_claude_payday_incomes(db, user))


def held_next_payday(db: Session, user, start: date) -> date | None:
    """Next payday on/after `start` as safe-to-spend sees it: the later of
    payday now and payday before Claude, while a Claude income change is
    unkept (T-12-9d, as `committed_window_end`). None with no payday at all."""
    from app.services.claude_keep import pre_claude_payday_incomes

    dates = [d for d in (next_payday(db, user, start), _first_payday(pre_claude_payday_incomes(db, user), start)) if d]
    return max(dates) if dates else None


def last_payday(db: Session, user, today: date) -> date | None:
    """Most recent payday income date on/before today (steps back from next_date)."""
    incomes = _payday_incomes(db, user)
    best: date | None = None
    for r in incomes:
        d = r.next_date
        if d > today:
            d = nth_date(r, index_on_or_after(r, today + timedelta(days=1)) - 1)
        if best is None or d > best:
            best = d
    return best
