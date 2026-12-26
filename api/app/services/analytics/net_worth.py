"""Net worth: manual-asset and liability totals and the reconstructed history
series. Every surface that shows net worth (summary, position, history,
projection) takes liabilities from `liabilities_total`, so they agree."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Account, AccountRole, Asset, AssetFlow, AssetValuation, Liability, Transaction

from app.services.balance_sign import credit_owed
from app.services import card_plans
from app.services.holdings.inputs import asset_inputs, without_investments
from app.services.holdings.projection import value_on
from app.services.liabilities import confirmed_commitment_ids, current_balance, is_linked

from .common import _add_months, _d, _load, _today, resolve_roles


def assets_total(db: Session, user, as_of: date | None = None, include_investments: bool = True) -> Decimal:
    """Sum of each asset's value on as_of, from the holding engine's
    `value_on` (ADR-002): its latest valuation on/before that day plus any
    linked contributions paid since. No as_of: its latest valuation.
    include_investments=False leaves out the investment kinds (owner D1)
    and nothing else."""
    day = as_of or date.max
    holdings = asset_inputs(db, user, Decimal(0))
    if not include_investments:
        holdings = without_investments(holdings, day)
    values = (value_on(h, day) for h in holdings)
    return sum((v for v in values if v is not None), Decimal(0))


def liabilities_total(db: Session, user, as_of: date | None = None) -> Decimal:
    """What the user owes on their liabilities (positive), at today's balance.

    In the history each one counts from the earlier of its start date and its
    as-of date: the debt existed before the user typed it in, so adding it
    shifts the whole series rather than showing a drop that month. Payments
    that start later still count from the as-of date (the debt is real now).
    """
    liabilities = db.query(Liability).filter(Liability.user_id == user.id).all()
    today = _today()
    confirmed = confirmed_commitment_ids(db, user.id)
    loans = sum(
        (
            current_balance(x, today, is_linked(x, confirmed)) for x in liabilities
            if as_of is None or min(x.start_date, x.balance_as_of) <= as_of
        ),
        Decimal(0),
    )
    # A card plan counts on its own only once its card has gone (owner D4,
    # T-12-5): inside its card it is in the card balance, or hidden until
    # its provider is confirmed.
    return loans + card_plans.standalone_owed(db, user, today, as_of)


def total_owed(cards_owed: Decimal, liabilities: Decimal) -> Decimal:
    """Everything the user owes: what is owed on cards (cards in credit
    don't offset it) plus the liabilities total. The one definition of
    "Total owed" (T-10-14a, sec S-6): the UI shows it and adds nothing."""
    return cards_owed + liabilities


def asset_decomposition(db: Session, user, months: int = 12) -> dict:
    """Contribution-vs-growth split of the manual-asset movement over a window.

    growth = Δvaluation − Σrecorded flows. An asset first valued *inside* the
    window is measured from its first sighting — coming into tracking is
    neither saving nor growth. The split is only as good as the flows the user
    records (an unrecorded deposit reads as growth), which the UI says out
    loud. Bank-account movement is deliberately out of scope — cash moving
    isn't market growth, and the ledger already explains it.
    """
    today = _today()
    start = _add_months(today, -months)

    assets = db.query(Asset).filter(Asset.user_id == user.id).all()
    assets_start = Decimal(0)
    assets_end = Decimal(0)
    # Per-asset baseline date: window start, or first sighting if later.
    baseline_date: dict = {}
    for asset in assets:
        if not asset.valuations:
            continue
        at_start = None
        for v in asset.valuations:  # ordered by valued_at
            if v.valued_at <= start:
                at_start = v.value
        assets_end += _d(asset.valuations[-1].value)
        if at_start is not None:
            assets_start += _d(at_start)
            baseline_date[asset.id] = start
        else:
            first = asset.valuations[0]
            assets_start += _d(first.value)
            baseline_date[asset.id] = first.valued_at

    # Flows after each asset's baseline. Amounts are encrypted — scope by the
    # user's assets in SQL, filter/sum in Python.
    rows = (
        db.query(AssetFlow)
        .join(Asset, AssetFlow.asset_id == Asset.id)
        .filter(
            Asset.user_id == user.id,
            AssetFlow.flow_date > start,
            AssetFlow.flow_date <= today,
        )
        .all()
    )
    counted = [f for f in rows if f.asset_id in baseline_date and f.flow_date > baseline_date[f.asset_id]]
    contributions = sum((_d(f.amount) for f in counted), Decimal(0))
    delta = assets_end - assets_start

    return {
        "start_date": start,
        "end_date": today,
        "assets_start": assets_start,
        "assets_end": assets_end,
        "assets_delta": delta,
        "contributions": contributions,
        "growth": delta - contributions,
        "flows_recorded": len(counted),
    }


def _net_worth_at(db: Session, user, points: list[date], include_investments: bool = True) -> list[dict]:
    """Net worth at each of `points` (sorted ascending).

    Bank balances are reconstructed by walking transactions backwards from the
    current balance; manual assets contribute their latest valuation on/before
    each date, and liabilities count from when they started (see
    `liabilities_total`).
    """
    accounts, settings = _load(db, user)
    roles = resolve_roles(accounts, settings)
    points = sorted(set(points))
    earliest = datetime.combine(points[0], datetime.min.time(), tzinfo=timezone.utc)

    bank_at: dict[date, Decimal] = {p: Decimal(0) for p in points}
    cards_at: dict[date, Decimal] = {p: Decimal(0) for p in points}
    for acc in accounts:
        role = roles[acc.id]
        if role == AccountRole.EXCLUDED:
            continue
        txs = (
            db.query(Transaction.transaction_date, Transaction.transaction_type, Transaction.amount)
            .filter(Transaction.account_id == acc.id, Transaction.transaction_date > earliest)
            .all()
        )
        for p in points:
            # Net signed flow after p: inflows positive, outflows negative.
            delta_after = sum(
                (
                    _d(amount) if getattr(ttype, "value", ttype) == "credit" else -_d(amount)
                    for tx_date, ttype, amount in txs
                    if tx_date.date() > p
                ),
                Decimal(0),
            )
            if role == AccountRole.CREDIT:
                # Owed grows with spending (debits): owed(p) = owed_now + delta_after.
                # In credit (overpaid) is negative owed, so net worth goes up.
                owed_at = credit_owed(acc) + delta_after
                bank_at[p] -= owed_at
                # Debt counts what is owed; a card in credit is Cash, as
                # total_owed never lets one offset debt.
                cards_at[p] += max(owed_at, Decimal(0))
            else:
                bank_at[p] += _d(acc.current_balance) - delta_after

    holdings = asset_inputs(db, user, Decimal(0))
    out = []
    for p in points:
        groups = _asset_groups(holdings, p)
        assets_at = sum(groups.values(), Decimal(0)) - (Decimal(0) if include_investments else groups["investments"])
        owed_at = liabilities_total(db, user, as_of=p)
        out.append(
            {
                "date": p.isoformat(),
                "bank": bank_at[p],
                "assets": assets_at,
                "liabilities": owed_at,
                "net_worth": bank_at[p] + assets_at - owed_at,
                # The four groups (ux T-11-2 A1) add up to net_worth:
                # cash + property - debt, plus investments when included.
                "cash": bank_at[p] + cards_at[p] + groups["cash"],  # bank without what cards owe
                "investments": groups["investments"],
                "property": groups["property"],
                "debt": cards_at[p] + owed_at - groups["debt"],
            }
        )
    return out


# Registry group -> net worth graph group. Savings are cash; property, other
# and unknown kinds are Property (nothing is dropped); a legacy debt asset
# (stored negative) is Debt, and so is any asset worth less than nothing on
# the day, investments too (lead / sec-2, fail-safe: "Include investments"
# never hides money owed), as on the balance sheet (Loans and finance).
_GRAPH_GROUP = {"investments": "investments", "savings": "cash", "property": "property", "debt": "debt"}


def _asset_groups(holdings, day: date) -> dict[str, Decimal]:
    """Each graph group's sum of the assets' values on `day` (signed as stored)."""
    groups = {"cash": Decimal(0), "investments": Decimal(0), "property": Decimal(0), "debt": Decimal(0)}
    for h in holdings:
        value = value_on(h, day)
        if value is None:
            continue
        group = "debt" if value < 0 else _GRAPH_GROUP.get(h.group, "property")
        groups[group] += value
    return groups


def net_worth_history(db: Session, user, months: int = 12, include_investments: bool = True) -> list[dict]:
    """Net worth at month-ends (plus today), looking back `months` months.
    include_investments=False: without the investment kinds (owner D1)."""
    today = _today()
    points: list[date] = [today]
    cursor = date(today.year, today.month, 1) - timedelta(days=1)
    for _ in range(months):
        points.append(cursor)
        cursor = date(cursor.year, cursor.month, 1) - timedelta(days=1)
    return _net_worth_at(db, user, points, include_investments)


# The horizons the position card reports. "all" runs from the first day we
# have any data for — earlier than that the reconstruction is just today's
# balance minus everything, which isn't a position, it's a guess.
POSITION_HORIZONS: tuple[tuple[str, str, int | None], ...] = (
    ("1m", "1 month", 1),
    ("3m", "3 months", 3),
    ("6m", "6 months", 6),
    ("1y", "1 year", 12),
    ("all", "All time", None),
)


def _earliest_data_date(db: Session, user) -> date | None:
    """First date any of the user's wealth data reaches back to: the oldest
    transaction on a counted account, or the oldest manual valuation."""
    accounts, settings = _load(db, user)
    roles = resolve_roles(accounts, settings)
    counted = [a.id for a in accounts if roles[a.id] != AccountRole.EXCLUDED]
    candidates: list[date] = []
    if counted:
        # Oldest row per account first, each one step into
        # ix_transactions_account_date. Asked for the oldest across several
        # accounts at once, Postgres can walk the date index through every
        # other user's older rows instead.
        oldest_in_account = (
            select(func.min(Transaction.transaction_date))
            .where(Transaction.account_id == Account.id)
            .correlate(Account)
            .scalar_subquery()
        )
        per_account = select(oldest_in_account.label("oldest")).where(Account.id.in_(counted)).subquery()
        first_tx = db.query(func.min(per_account.c.oldest)).scalar()
        if first_tx:
            candidates.append(first_tx.date())
    first_val = (
        db.query(AssetValuation.valued_at)
        .join(Asset, AssetValuation.asset_id == Asset.id)
        .filter(Asset.user_id == user.id)
        .order_by(AssetValuation.valued_at.asc())
        .first()
    )
    if first_val:
        candidates.append(first_val[0])
    return min(candidates) if candidates else None


def net_worth_position(db: Session, user) -> dict:
    """Where the user stands today, and how far that has moved.

    One row per horizon in POSITION_HORIZONS: the reconstructed net worth at
    exactly that far back, the £ change since, and the % change (None when
    the starting point was zero or negative — a percentage of a debt is
    noise). A horizon that reaches back before the earliest data we hold is
    marked unavailable rather than reported as a change from "nothing".
    """
    today = _today()
    since = _earliest_data_date(db, user)

    from_dates: dict[str, date | None] = {}
    for key, _label, months in POSITION_HORIZONS:
        if months is None:
            from_dates[key] = since
        else:
            from_dates[key] = _add_months(today, -months)

    points = [today] + [d for d in from_dates.values() if d is not None and d < today]
    series = {row["date"]: row for row in _net_worth_at(db, user, points)}
    now = series[today.isoformat()]

    changes = []
    for key, label, _months in POSITION_HORIZONS:
        from_date = from_dates[key]
        # `since` itself is inclusive: data starts that day, so a horizon
        # beginning there is fully covered.
        available = (
            since is not None and from_date is not None and from_date >= since and from_date < today
        )
        row: dict = {
            "key": key,
            "label": label,
            "from_date": from_date,
            "available": available,
            "from_value": None,
            "change": None,
            "change_pct": None,
        }
        if available:
            start = series[from_date.isoformat()]["net_worth"]
            change = now["net_worth"] - start
            row["from_value"] = start
            row["change"] = change
            if start > 0:
                row["change_pct"] = (change / start * 100).quantize(Decimal("0.1"))
        changes.append(row)

    return {
        "as_of": today,
        "net_worth": now["net_worth"],
        "bank": now["bank"],
        "assets": now["assets"],
        "liabilities": now["liabilities"],
        "since": since,
        "changes": changes,
    }
