import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, StrictBool, field_validator, model_serializer, model_validator

from app.core.clock import uk_today
from app.core.display_text import has_hidden_characters, visible_text
from app.models.account import AccountType
from app.models.transaction import TransactionType


# --- User Schemas ---


class UserCreate(BaseModel):
    """Schema for creating a user."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class UserResponse(BaseModel):
    """Schema for user in API responses."""

    id: uuid.UUID
    email: str
    created_at: datetime
    has_bank_connection: bool = False

    model_config = ConfigDict(from_attributes=True)


class RegisterResponse(UserResponse):
    """Registration result: the user plus their one-time recovery code.

    The recovery code is shown exactly once — it is never stored in a
    recoverable form, only used to wrap the user's data-encryption key.
    """

    recovery_code: str


class ForgotPasswordRequest(BaseModel):
    """Request a password reset email."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Set a new password using an emailed reset token.

    Without the recovery code the user's data-encryption key cannot be
    recovered: a new one is issued and existing bank data is purged (it can be
    rebuilt by re-syncing from the bank).
    """

    token: str
    new_password: str = Field(min_length=8, max_length=128)
    recovery_code: str | None = None


class ChangePasswordRequest(BaseModel):
    """Change password while logged in (rewraps the DEK — no data loss)."""

    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class DeleteAccountRequest(BaseModel):
    """Confirm account deletion with the current password."""

    password: str


# --- Asset Schemas ---


# Bounds on holding inputs (sec T-11-4): the projection engine must stay
# finite and fast at the extremes, so the API refuses anything outside them.
MAX_HOLDING_AMOUNT = Decimal("10000000")
GrowthPct = Annotated[Decimal, Field(ge=-100, le=50)]
HoldingValue = Annotated[Decimal, Field(ge=-MAX_HOLDING_AMOUNT, le=MAX_HOLDING_AMOUNT)]
Contribution = Annotated[Decimal, Field(ge=0, le=MAX_HOLDING_AMOUNT)]
MAX_TARGET = Decimal("100000000")
# A query flag that takes only "true" or "false" (sec T-11-4: FastAPI's
# bool would also take yes/no/on/off/1/0).
StrictBoolQuery = Literal["true", "false"]


class AssetValuationCreate(BaseModel):
    """Record an asset's value as of a date (defaults to today)."""

    value: HoldingValue
    valued_at: date | None = None


# A holding's name: visible text (its contribution becomes a label, T-12-12).
AssetName = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(visible_text)]


class AssetCreate(BaseModel):
    name: AssetName
    asset_type: str = Field(default="other", pattern="^(isa|savings|investment|pension|property|crypto|other|mortgage|loan|other_liability)$")
    value: HoldingValue
    valued_at: date | None = None
    # Projection assumption (%/yr, may be negative). Null → projection default.
    assumed_growth_pct: GrowthPct | None = None
    # Planned monthly saving into this asset (paydown when it's a liability).
    monthly_contribution: Contribution | None = None


class AssetUpdate(BaseModel):
    # Checked for hidden characters in the route, only when it changes (a
    # name stored before the check is sent back by the edit form; sec-1 on #249).
    name: str | None = Field(default=None, min_length=1, max_length=100)
    asset_type: str | None = Field(
        default=None, pattern="^(isa|savings|investment|pension|property|crypto|other|mortgage|loan|other_liability)$"
    )
    assumed_growth_pct: GrowthPct | None = None
    monthly_contribution: Contribution | None = None


class AssetValuationResponse(BaseModel):
    id: uuid.UUID
    value: Decimal
    valued_at: date

    model_config = ConfigDict(from_attributes=True)


class LinkedBill(BaseModel):
    """The bill carrying a holding's contribution, with its terms (the form
    and the row show them; the holding's own figure is cleared when linked)."""

    id: uuid.UUID
    label: str
    amount: Decimal
    next_date: date
    pay_from_account_id: uuid.UUID | None = None
    # True when nilu created the bill (opting out deletes it); false when it
    # was the user's own bill (opting out keeps it).
    created: bool = False


class AssetResponse(BaseModel):
    id: uuid.UUID
    name: str
    asset_type: str
    assumed_growth_pct: Decimal | None = None
    monthly_contribution: Decimal | None = None
    valuations: list[AssetValuationResponse] = []
    # The bill that carries its contribution (T-11-3c), when linked.
    linked_commitment: LinkedBill | None = None
    # The holding engine's value today (the same as net worth): the latest
    # value plus linked contributions paid since. Null before a first value.
    value_today: Decimal | None = None
    # A property with a mortgage (T-12-6b): what its mortgages owe today and
    # value today minus that. Display only, never in a total; null otherwise.
    mortgage_owed: Decimal | None = None
    equity: Decimal | None = None

    model_config = ConfigDict(from_attributes=True)


class GraphHistoryPoint(BaseModel):
    date: date
    worth: Decimal


class GraphForecastPoint(BaseModel):
    date: date
    worth: Decimal
    paid_in: Decimal


class GraphAnswer(BaseModel):
    months: int
    worth_about: Decimal
    paid_in: Decimal


class InvestmentSeries(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    value_today: Decimal
    value_as_of: date
    growth_pct: Decimal
    monthly_contribution: Decimal
    history: list[GraphHistoryPoint]
    forecast: list[GraphForecastPoint]


class InvestmentTotal(BaseModel):
    value_today: Decimal
    monthly_contribution: Decimal
    history: list[GraphHistoryPoint]
    forecast: list[GraphForecastPoint]
    answer: GraphAnswer | None = None


class InvestmentGraph(BaseModel):
    """The investment graphs: an estimate from the user's own %, not advice."""

    as_of: date
    months: int
    holdings: list[InvestmentSeries]
    total: InvestmentTotal


class NetWorthPoint(BaseModel):
    date: date
    bank: Decimal
    assets: Decimal
    # Owed on liabilities (positive); net_worth = bank + assets - liabilities.
    liabilities: Decimal = Decimal(0)
    net_worth: Decimal
    # The graph groups (T-11-6, ux T-11-2): net_worth = cash + property -
    # debt, plus investments unless include_investments=false (the figure is
    # still given so the key can say "Not included").
    cash: Decimal = Decimal(0)
    investments: Decimal = Decimal(0)
    property: Decimal = Decimal(0)
    debt: Decimal = Decimal(0)


class NetWorthChange(BaseModel):
    """How net worth moved over one horizon (1m/3m/6m/1y/all)."""

    key: str
    label: str
    from_date: date | None
    # False when the horizon reaches back before any data we hold.
    available: bool
    from_value: Decimal | None
    change: Decimal | None
    # Percent of the starting value; null when that start was ≤ 0.
    change_pct: Decimal | None


class NetWorthPosition(BaseModel):
    """Today's net worth and its movement over several horizons."""

    as_of: date
    net_worth: Decimal
    bank: Decimal
    assets: Decimal
    liabilities: Decimal = Decimal(0)
    # First date any wealth data reaches back to (transactions or valuations).
    since: date | None
    changes: list[NetWorthChange]


class AssetFlowCreate(BaseModel):
    """Record money added to (+) or withdrawn from (−) an asset."""

    amount: Decimal
    flow_date: date | None = None


class AssetFlowResponse(BaseModel):
    id: uuid.UUID
    amount: Decimal
    flow_date: date

    model_config = ConfigDict(from_attributes=True)


class AssetDecomposition(BaseModel):
    """Contribution-vs-growth split of manual-asset movement over a window."""

    start_date: date
    end_date: date
    assets_start: Decimal
    assets_end: Decimal
    assets_delta: Decimal
    contributions: Decimal
    growth: Decimal
    flows_recorded: int


class NudgeCta(BaseModel):
    """"Raise to £550": the app sets this budget's limit through the normal
    budget update (T-24-5)."""

    label: str
    budget_id: uuid.UUID
    new_limit_pounds: int


class NudgeResponse(BaseModel):
    """An honest, dismissible observation: a fact + its arithmetic and source."""

    id: str
    rank: int
    body: str
    detail: str
    # A published source for nudges that cite one (rates, FSCS). Null for a
    # nudge about the user's own data, e.g. duplicate commitments (T-08-25).
    source: str | None
    as_of: date | None
    # "Eating out will go over" (T-24-5); null for nudges with body only.
    title: str | None = None
    cta: NudgeCta | None = None


class ProjectionPoint(BaseModel):
    date: date
    value: Decimal
    # Component breakdown: cash buffer (drained first in negative months),
    # the swept-surplus bucket, manual assets, and what is owed on
    # liabilities (value = cash + invested + assets - liabilities).
    cash: Decimal | None = None
    invested: Decimal | None = None
    assets: Decimal | None = None
    liabilities: Decimal | None = None


class AssetAssumption(BaseModel):
    name: str
    growth_pct: Decimal
    monthly_contribution: Decimal = Decimal(0)


class SampledMonth(BaseModel):
    month: str  # YYYY-MM
    total: Decimal


class ContributionBasis(BaseModel):
    """The cashflow arithmetic behind a derived contribution."""

    income_monthly: Decimal
    bills_monthly: Decimal
    avg_spending_monthly: Decimal
    # The cash surplus: income - bills - spending - unlinked contributions.
    contribution: Decimal
    spending_months_sampled: int
    # Holdings' unlinked monthly contributions, moved from cash into them
    # (net worth neutral, T-12-0). Linked ones are in bills.
    contributions_monthly: Decimal = Decimal(0)
    # False = the "all my future cashflow into my wealth" scenario: the
    # measured average is shown but NOT subtracted from the surplus.
    spending_subtracted: bool = True
    # What was actually subtracted, and where it came from: the history
    # measurement ('measured') or the user's own estimate ('custom').
    spending_applied: Decimal = Decimal(0)
    spending_source: str = "measured"
    # T-10-15, only when the request sent `spending_source`: what was asked
    # for, what was used (budgets / average / estimate / none), the active
    # unpaused budget total a month, and whether budgets fell back to the
    # average because that total is £0.
    spending_choice: Literal["budgets", "average", "none"] | None = None
    spending_used: Literal["budgets", "average", "estimate", "none"] | None = None
    budgets_monthly: Decimal | None = None
    budgets_fallback: bool = False
    # The evidence: each sampled month's measured spending.
    sampled_months: list[SampledMonth] = []


class ProjectionResponse(BaseModel):
    """A net-worth projection from stated assumptions — an estimate, not advice."""

    current_net_worth: Decimal
    target_amount: Decimal | None
    target_date: date | None
    monthly_contribution: Decimal
    contribution_basis: ContributionBasis | None = None
    annual_growth_pct: Decimal
    # 'cashflow': the surplus series comes from the same engine as the
    # Cashflow forecast; 'custom': a flat user-typed amount.
    mode: str = "custom"
    bank_component: Decimal = Decimal(0)
    asset_assumptions: list[AssetAssumption] = []
    as_of: date
    timeline: list[ProjectionPoint]


# --- Categorization Rule Schemas ---


class RuleCreate(BaseModel):
    """Create a categorization rule."""

    pattern: str = Field(min_length=1, max_length=200)
    match_type: str = Field(default="contains", pattern="^(exact|contains|regex)$")
    match_field: str = Field(default="any", pattern="^(any|merchant|description)$")
    category: str = Field(min_length=1, max_length=100)
    # Optional noise reclassification: matching transactions also count as
    # this (transfer/card_payment/spending) in spending figures.
    counts_as: str | None = Field(default=None, pattern="^(spending|transfer|card_payment)$")
    pack_id: uuid.UUID | None = None


class RuleUpdate(BaseModel):
    """Update a categorization rule."""

    pattern: str | None = Field(default=None, min_length=1, max_length=200)
    match_type: str | None = Field(default=None, pattern="^(exact|contains|regex)$")
    match_field: str | None = Field(default=None, pattern="^(any|merchant|description)$")
    category: str | None = Field(default=None, min_length=1, max_length=100)
    counts_as: str | None = Field(default=None, pattern="^(spending|transfer|card_payment)$")
    enabled: bool | None = None


class RuleResponse(BaseModel):
    id: uuid.UUID
    pack_id: uuid.UUID | None
    pattern: str
    match_type: str
    match_field: str
    category: str
    counts_as: str | None = None
    source: str
    enabled: bool
    # A stored regex the matching engine can't run, and why (set by the
    # list route); null when the rule runs.
    cant_run: str | None = None

    model_config = ConfigDict(from_attributes=True)


class RulePackCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class RulePackBulkRule(BaseModel):
    """One rule inside a bulk pack create (pack_id comes from the parent)."""

    pattern: str = Field(min_length=1, max_length=200)
    match_type: str = Field(default="contains", pattern="^(exact|contains|regex)$")
    match_field: str = Field(default="any", pattern="^(any|merchant|description)$")
    category: str = Field(min_length=1, max_length=100)
    counts_as: str | None = Field(default=None, pattern="^(spending|transfer|card_payment)$")


class RulePackBulkCreate(BaseModel):
    """Create a pack and all its rules in one reviewed request.

    Additive only: it can create a new pack, never edit or delete an existing
    one. Undo is deleting the pack, which cascades to its rules.
    """

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    rules: list[RulePackBulkRule] = Field(min_length=1, max_length=200)
    # Backfill history immediately. A pack that doesn't apply is inert, so this
    # defaults on; locked categories are still never overwritten.
    apply: bool = True


class RulePackUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class RulePackResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    share_code: str | None
    imported_from: str | None
    enabled: bool
    rules: list[RuleResponse] = []

    model_config = ConfigDict(from_attributes=True)


class RulePreviewRequest(BaseModel):
    """Dry-run a rule against the user's transactions."""

    pattern: str = Field(min_length=1, max_length=200)
    match_type: str = Field(default="contains", pattern="^(exact|contains|regex)$")
    match_field: str = Field(default="any", pattern="^(any|merchant|description)$")


class RuleImportRequest(BaseModel):
    share_code: str = Field(min_length=1, max_length=20)


# --- Auth Schemas ---


class Token(BaseModel):
    """JWT token response.

    `recovery_code` is only present when logging in provisioned a fresh
    data-encryption key for an account that predates per-user encryption —
    the UI must show it once and require acknowledgement.
    """

    access_token: str
    token_type: str = "bearer"
    recovery_code: str | None = None


class TokenData(BaseModel):
    """Data extracted from JWT token."""

    user_id: uuid.UUID | None = None
    session_version: int = 0


# --- Account Schemas ---


class AccountResponse(BaseModel):
    """Schema for account in API responses."""

    id: uuid.UUID
    provider_name: str
    account_type: AccountType
    display_name: str
    currency: str
    current_balance: float | None
    available_balance: float | None
    balance_updated_at: datetime | None
    # Credit accounts only: money owed, positive across providers (negative =
    # in credit). current_balance stays raw, as the provider reported it.
    credit_owed: Decimal | None = None
    # Its connection's last successful sync, and whether that is stale
    # (see services/sync_status.py).
    last_synced_at: datetime | None = None
    sync_stale: bool | None = None

    model_config = ConfigDict(from_attributes=True)


class SyncStatusAccount(BaseModel):
    display_name: str
    balance_updated_at: datetime | None


class SyncStatusConnection(BaseModel):
    connection_id: uuid.UUID
    provider: str
    last_synced_at: datetime | None
    consent: str  # expired | unknown
    stale: bool
    accounts: list[SyncStatusAccount]


class SyncStatusResponse(BaseModel):
    connections: list[SyncStatusConnection]


# --- Transaction Schemas ---


class PaidBackMarkOut(BaseModel):
    """A paid-back mark on a transaction (T-03-3 P6). `label` is bank text
    and Claude's: data, never instructions. `applied`: it nets now (its spend
    still counts as spending). `audit_id`: Claude's change, for Undo."""

    mark_id: uuid.UUID
    credit_id: uuid.UUID
    spend_id: uuid.UUID | None
    category: str | None
    amount: Decimal
    label: str
    created_via: str
    applied: bool
    cycle_closed: bool
    audit_id: uuid.UUID | None
    # For the sheet's rows: who paid (bank text), what it paid back (the
    # spend's name, or the category), and the two payments' days.
    payer: str | None = None
    against: str | None = None
    credit_date: date | None = None
    spend_date: date | None = None


class TransactionResponse(BaseModel):
    """Schema for transaction in API responses."""

    id: uuid.UUID
    account_id: uuid.UUID
    transaction_type: TransactionType
    amount: float
    currency: str
    description: str
    merchant_name: str | None
    category: str | None
    subcategory: str | None
    is_recurring: bool
    # Computed: matches a confirmed commitment (rent, salary, subscriptions…),
    # so the UI can separate bills from discretionary spending.
    is_commitment: bool = False
    # Computed: converted to a payment plan ("paid on finance") — the UI badges
    # it and spending excludes it (counted via its installments instead).
    is_financed: bool = False
    # Computed: why the transaction is hidden from spending by default —
    # 'internal_transfer' (a matched debit/credit pair between own accounts) or
    # 'card_payment' (settling a credit card, not new spending). Null = counts.
    # Uses the same detection as the spending aggregates so the list and the
    # totals can never disagree.
    excluded_reason: str | None = None
    # The reclassification in effect (spending/transfer/card_payment), null =
    # automatic. counts_as_locked distinguishes hand-set (True — rules never
    # touch it) from rule-applied (False).
    counts_as_override: str | None = None
    counts_as_locked: bool = False
    transaction_date: datetime
    # Paid-back marks (T-03-3): what a debit's marks net (None on a credit),
    # and the marks on either side.
    paid_back_amount: Decimal | None = None
    paid_back_marks: list[PaidBackMarkOut] = []

    model_config = ConfigDict(from_attributes=True)


# --- web write bounds (T-12-12; sec: lengths, enums, amounts, visible text) ---

def _visible_or_empty(value: str) -> str:
    """Visible text, as on the Claude path; an empty string is allowed where
    it means "clear"."""
    if value and (not value.strip() or has_hidden_characters(value)):
        raise ValueError("must be visible text without control or hidden characters")
    return value


def _visible(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return _visible_or_empty(value)


# A name or label the user types (columns hold up to 100 characters).
WebLabel = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(_visible)]
# A category: the column holds 100; "" or null clears it.
WebCategory = Annotated[str, Field(max_length=100), AfterValidator(_visible_or_empty)]
# Merchant text a commitment matches on; "" clears the match key.
WebMatchText = Annotated[str, Field(max_length=200), AfterValidator(_visible_or_empty)]
WEB_MAX_AMOUNT = Decimal("1000000")
# An amount of money the web writes: above 0, at most £1,000,000, pence.
WebAmount = Annotated[Decimal, Field(gt=0, le=WEB_MAX_AMOUNT, decimal_places=2)]
# A fee: 0 or more.
WebFee = Annotated[Decimal, Field(ge=0, le=WEB_MAX_AMOUNT, decimal_places=2)]
WebCadence = Literal["weekly", "monthly", "every_n_months", "custom_days"]
IntervalDays = Annotated[int, Field(ge=1, le=366)]
IntervalMonths = Annotated[int, Field(ge=1, le=24)]


def changed_label_error(value: str) -> str | None:
    """Why a new label isn't allowed (WebLabel's rule), or None."""
    if not 1 <= len(value) <= 100:
        return "must be 1 to 100 characters"
    try:
        _visible(value)
    except ValueError as exc:
        return str(exc)
    return None


def changed_amount_error(value: Decimal) -> str | None:
    """Why a new amount isn't allowed (WebAmount's rule), or None."""
    if not Decimal(0) < value <= WEB_MAX_AMOUNT:
        return "must be above 0 and at most 1,000,000"
    if value != value.quantize(Decimal("0.01")):
        return "must have at most 2 decimal places"
    return None


def changed_interval_days_error(value: int) -> str | None:
    return None if 1 <= value <= 366 else "must be from 1 to 366"


def changed_interval_months_error(value: int) -> str | None:
    return None if 1 <= value <= 24 else "must be from 1 to 24"


class TransactionUpdate(BaseModel):
    """Schema for updating transaction fields."""

    category: WebCategory | None = None
    subcategory: WebCategory | None = None
    # Reclassify what this transaction counts as; explicit null returns it to
    # automatic detection (field absent = leave unchanged).
    counts_as: str | None = Field(default=None, pattern="^(spending|transfer|card_payment)$")


# The most transactions one bulk category change takes (20 pages of the list).
BULK_CATEGORY_MAX = 1000


class BulkCategoryUpdate(BaseModel):
    """One category for many transactions; null or "" clears it."""

    transaction_ids: list[uuid.UUID] = Field(min_length=1, max_length=BULK_CATEGORY_MAX)
    # Required, so a body that forgets it is refused rather than clearing.
    category: WebCategory | None


class BulkCategoryResponse(BaseModel):
    updated: int  # distinct transactions named, not the ones the rule spread to


class TransactionListResponse(BaseModel):
    """Paginated list of transactions."""

    items: list[TransactionResponse]
    total: int
    page: int
    page_size: int


class TransactionFacetsResponse(BaseModel):
    """Distinct values for the transaction-list filter dropdowns."""

    categories: list[str]
    merchants: list[str]


# --- Insight Schemas ---


class SpendingByCategory(BaseModel):
    """Spending breakdown by category."""

    category: str
    total_amount: Decimal
    transaction_count: int
    percentage: float


class RecurringPayment(BaseModel):
    """Detected recurring payment."""

    merchant_name: str
    average_amount: Decimal
    frequency: str  # "weekly", "monthly", "yearly"
    total_spent: Decimal
    transaction_count: int


class OpportunityCost(BaseModel):
    """Opportunity cost calculation."""

    original_amount: Decimal
    potential_value: Decimal
    growth_amount: Decimal
    growth_percentage: float
    investment_type: str  # e.g., "S&P 500"
    time_period_years: int


# --- Banking Schemas ---


class BankConnectionURL(BaseModel):
    """Bank connection authorization URL."""

    auth_url: str
    message: str = "Visit this URL to connect your bank account"


class BankConnectionCallback(BaseModel):
    """Bank connection OAuth callback data."""

    code: str
    state: str


class SyncAccountsResponse(BaseModel):
    """Response from syncing accounts."""

    accounts_synced: int
    accounts: list[AccountResponse]
    message: str


class BankSyncConnectionResult(BaseModel):
    """One connection's outcome. `status` is synced | reconnect | failed |
    not_attempted (the sync's time budget ran out before it was reached);
    never the exception text, which can name URLs or provider detail."""

    connection_id: str
    provider: str
    status: Literal["synced", "reconnect", "failed", "not_attempted"]
    accounts_synced: int
    transactions_synced: int
    # Accounts whose transactions couldn't be fetched (a card the bank
    # refuses or doesn't offer, a timeout); the others still synced (T-08-24).
    accounts_skipped: int = 0


class BankSyncResponse(BaseModel):
    """Result of POST /banking/sync (accounts, then transactions, per bank)."""

    connections: list[BankSyncConnectionResult]
    accounts_synced: int
    transactions_synced: int


class SyncTransactionsRequest(BaseModel):
    """Request to sync transactions."""

    days: int = 90


class SyncTransactionsResponse(BaseModel):
    """Response from syncing transactions."""

    transactions_synced: int
    message: str


# --- Analytics / Cashflow Schemas ---


# Longest gap between card repayments the settings accept (every N months).
MAX_REPAYMENT_INTERVAL_MONTHS = 24


# Enums on write (T-10-4a). Stored rows may still hold legacy free text;
# reads tolerate it and compute fail-safe. Kept equal to the model enums by
# tests/unit/test_settings_enums.py.
AccountRoleName = Literal["spending", "savings", "credit", "excluded"]
RepaymentStrategyName = Literal[
    "full_balance", "fixed", "installments", "minimum_percent", "scheduled", "statement_balance",
]
RepaymentCadenceName = Literal["monthly", "end_of_month", "every_n_months", "weekly", "card_due_date"]
# Fields that only mean something on a credit account.
REPAYMENT_FIELDS = (
    "repayment_cadence", "repayment_interval_months", "repayment_day", "repayment_anchor_date",
    "repayment_strategy", "repayment_fixed_amount", "repayment_installments", "pay_from_account_id",
    "instalment_card", "card_apr",
)
# The ones that decide when repayments fall and how the balance is spread.
REPAYMENT_SCHEDULE_FIELDS = (
    "repayment_cadence", "repayment_interval_months", "repayment_day", "repayment_anchor_date", "repayment_strategy",
)


class AccountSettingUpdate(BaseModel):
    """Patch an account's cashflow settings (all optional). Repayment fields
    are refused (422) on an account whose role isn't credit; the route
    checks that against the merged role."""

    role: AccountRoleName | None = None
    overdraft_limit: Decimal | None = None
    repayment_cadence: RepaymentCadenceName | None = None
    repayment_interval_months: int | None = Field(default=None, ge=1, le=MAX_REPAYMENT_INTERVAL_MONTHS)
    repayment_day: int | None = Field(default=None, ge=1, le=31)
    repayment_anchor_date: date | None = None
    repayment_strategy: RepaymentStrategyName | None = None
    repayment_fixed_amount: Decimal | None = None
    repayment_installments: int | None = Field(default=None, ge=1, le=120)
    pay_from_account_id: uuid.UUID | None = None
    # The user marks a card as instalment-type; only then may it use `scheduled`.
    instalment_card: StrictBool | None = None
    # Optional, for the interest warning (T-10-5); null clears it. Never a float.
    card_apr: Annotated[
        Decimal, Field(ge=0, le=100, decimal_places=2), BeforeValidator(lambda v: _refuse_float(v)),
    ] | None = None

    @model_validator(mode="after")
    def _no_cleared_strategy(self) -> "AccountSettingUpdate":
        for name in ("role", "repayment_strategy", "instalment_card"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be cleared")
        return self


class RepaymentSkipResponse(BaseModel):
    skipped_due_date: date


class RepaymentPart(BaseModel):
    """One part of a card bill (T-12-7a): the statement's still-due amount,
    the spend since it, or the whole balance with no statement."""
    kind: Literal["statement", "spent_since", "balance"]
    amount: Decimal


class NextRepayment(BaseModel):
    account_id: str
    label: str
    amount: Decimal
    due_date: date
    # A projection (the spend since the statement, or the balance with no
    # statement), not a real statement; the parts sum to the amount.
    projected: bool = False
    parts: list[RepaymentPart] = []


class SummaryStatement(BaseModel):
    """A card's current statement in the summary (T-10-14a). No ids."""
    statement_balance: Decimal
    due_date: date
    paid: bool
    # Due date passed and no newer statement entered.
    missing: bool


class CashflowAccount(BaseModel):
    id: str
    display_name: str
    provider_name: str
    account_type: str
    role: str
    current_balance: Decimal | None  # raw, as the provider reported it
    # Credit accounts only: money owed, positive across providers (negative =
    # in credit). None for other roles.
    credit_owed: Decimal | None = None
    overdraft_limit: Decimal | None
    repayment_cadence: str | None = None
    repayment_day: int | None = None
    repayment_interval_months: int | None = None
    repayment_anchor_date: date | None = None
    repayment_strategy: str | None = None
    repayment_fixed_amount: Decimal | None = None
    repayment_installments: int | None = None
    pay_from_account_id: str | None = None
    instalment_card: bool = False
    # A standard card on the `scheduled` strategy (allowed before T-10-4a):
    # the card settings show a "fix this" notice. Nothing changes by itself.
    repayment_fix_needed: bool = False
    # Credit accounts only: the current statement, or None when none is
    # entered. The key is left out for every other role (T-10-14a).
    statement: SummaryStatement | None = None

    @model_serializer(mode="wrap")
    def _statement_on_cards_only(self, handler):
        data = handler(self)
        if self.role != "credit":
            data.pop("statement", None)
        return data


class CashflowSummary(BaseModel):
    available_cash: Decimal
    overdraft_cushion: Decimal
    credit_owed: Decimal
    savings_total: Decimal = Decimal(0)
    assets_total: Decimal = Decimal(0)
    liabilities_total: Decimal = Decimal(0)
    # Value today of the investment kinds (owner D1), T-11-7.
    investments_total: Decimal = Decimal(0)
    # Cards owed + liabilities_total, from net_worth.total_owed (T-10-14a).
    total_owed: Decimal = Decimal(0)
    net_worth: Decimal
    committed_before_payday: Decimal
    safe_to_spend: Decimal
    savable: Decimal
    # Income Claude raised or confirmed that the user hasn't kept yet, held
    # back from savable (T-08-20, D4). 0 when nothing is pending.
    savable_pending_keep_total: Decimal = Decimal(0)
    # Bills Claude removed, lowered or moved later that the user hasn't kept:
    # still counted in committed_before_payday, so held back from safe to
    # spend (T-08-21b, D5). 0 when nothing is pending.
    safe_to_spend_pending_keep_total: Decimal = Decimal(0)
    next_payday: date | None
    next_repayments: list[NextRepayment]
    accounts: list[CashflowAccount]


class CommitmentResponse(BaseModel):
    id: uuid.UUID
    direction: str
    label: str
    amount: Decimal
    cadence: str
    interval_days: int | None
    interval_months: int | None
    next_date: date
    source: str
    status: str
    account_id: uuid.UUID | None
    match_key: str | None = None
    is_payday: bool = False
    # The credit card this commitment repays, and who linked it (auto | user).
    card_account_id: uuid.UUID | None = None
    card_link_source: str | None = None
    # Claude's latest change still in effect (links to /changes#change-{id}).
    changed_by_claude: "ClaudeMarker | None" = None
    # Income only: the latest expected payment hasn't arrived (T-08-10). It is
    # shown, never counted. expected_date is that payment's date.
    late: bool = False
    expected_date: date | None = None
    # A Claude change that would make the figures look better: "pending"
    # until the user keeps it in the app, then "kept" (T-08-20, T-08-21b).
    # keep_kind: "income" (held from savable) or "expense_cut" (held in safe
    # to spend); null when keep is.
    keep: str | None = None
    keep_kind: str | None = None
    kept_at: datetime | None = None
    # It carries a liability's repayment (T-10-8): amount, cadence, dates and
    # status change only through the liability (edits get 409).
    linked_liability: bool = False
    # Carries a holding's contribution (ADR-002): edit it through the holding.
    linked_holding: bool = False
    # Of those, a mortgage's repayment (T-12-6): "Follows your mortgage".
    linked_mortgage: bool = False
    # The audit rows the app's Keep button keeps (the pending ones), oldest first.
    keep_audit_ids: list[uuid.UUID] = []
    # While pending: the before-Claude amount / next date the figures still
    # use, for each that Claude moved the favourable way (ux KP18); else null.
    held_amount: Decimal | None = None
    held_next_date: date | None = None
    # The category of its most recent matched payment; null with none
    # (T-24-2). Stored text: compare by exact string only.
    category: str | None = None

    model_config = ConfigDict(from_attributes=True)


class CommitmentFromTransaction(BaseModel):
    """Mark an existing transaction as recurring."""

    transaction_id: uuid.UUID
    cadence: str = "monthly"  # weekly | monthly | every_n_months


class CommitmentCreate(BaseModel):
    """Manually add a commitment."""

    direction: Literal["income", "expense"]
    label: WebLabel
    amount: WebAmount
    cadence: WebCadence = "monthly"
    interval_days: IntervalDays | None = None
    interval_months: IntervalMonths | None = None
    next_date: date
    account_id: uuid.UUID | None = None
    # Optional merchant/description text to match transactions against, so a
    # manually-added commitment (e.g. "Rent") actually excludes its real
    # transactions even when their description differs from the label.
    match_merchant: WebMatchText | None = None


class CommitmentUpdate(BaseModel):
    """Confirm/dismiss or edit a commitment (all optional)."""

    status: Literal["suggested", "confirmed", "dismissed"] | None = None
    # The edit form sends the label back with every save, and a detected
    # label is bank text (it can be long or hold a tab), so only a *changed*
    # label is held to `WebLabel` (`changed_label_error`, in the route).
    label: str | None = Field(default=None, max_length=500)
    # Likewise the amount: one stored before the cap existed is sent back
    # unchanged, so only a *changed* amount is held to `WebAmount`
    # (`changed_amount_error`, in the route; sec-1 on #245).
    amount: Annotated[Decimal, Field(gt=0)] | None = None
    cadence: WebCadence | None = None
    # Sent back unchanged too (detected intervals predate the bounds), so
    # the bounds apply only to a change (`changed_interval_*_error`).
    interval_days: Annotated[int, Field(ge=1)] | None = None
    interval_months: Annotated[int, Field(ge=1)] | None = None
    next_date: date | None = None
    account_id: uuid.UUID | None = None
    # See CommitmentCreate.match_merchant. Empty string clears the match key.
    match_merchant: WebMatchText | None = None
    # "This is my payday" — only meaningful on income; the payday calc ignores
    # the flag on expenses.
    is_payday: bool | None = None
    # The credit card this commitment repays; null = explicitly "no card".
    # Either way the request-time linker leaves it alone from then on.
    card_account_id: uuid.UUID | None = None


class ForecastEvent(BaseModel):
    label: str
    amount: Decimal  # signed: income +, expense/repayment −
    kind: str        # income | expense | repayment
    # The commitment an income/expense event comes from (the UI names a
    # loan's linked bill by it); None for repayments and planned items.
    commitment_id: str | None = None
    # A card repayment that is a projection (the spend since the statement,
    # or the balance with none), not a real statement (T-12-7a).
    projected: bool = False


class ForecastPoint(BaseModel):
    date: date
    balance: Decimal
    events: list[ForecastEvent]


class AccountBreach(BaseModel):
    """First day one spending account goes below its own line."""
    account_id: str | None  # None = events with no spending account to land on
    account_name: str | None
    date: date
    balance: Decimal
    floor: Decimal  # -|overdraft limit|, or 0 when no limit is recorded
    kind: str       # overdraft (below floor) | zero (below £0, inside limit)


class LatePlanned(BaseModel):
    """Expected income that hasn't arrived a week after its date: listed, not counted."""
    label: str
    amount: Decimal
    expected_date: date


class LateIncomeItem(BaseModel):
    """A recurring income that hasn't arrived: listed, never counted (T-08-10)."""
    label: str
    amount: Decimal
    expected_date: date
    commitment_id: uuid.UUID


class ForecastResponse(BaseModel):
    horizon: str
    horizon_end: date
    start_balance: Decimal
    end_balance: Decimal
    min_balance: Decimal
    min_date: date
    overdraft_limit: Decimal  # pooled across spending accounts (chart line only)
    breaches: list[str]       # pooled kinds plus every per-account kind
    account_breaches: list[AccountBreach]
    # Spending account that events with no account of their own were put on
    # for the per-account check. A heuristic (highest balance); None = no
    # spending account.
    unassigned_attributed_to: str | None
    timeline: list[ForecastPoint]
    late_planned: list[LatePlanned] = []
    late_income: list[LateIncomeItem] = []
    # Budgets on Cashflow (T-09-14): null with no active, unpaused budget or
    # no payday. Never changes anything above.
    budget_projection: "BudgetProjection | None" = None
    # Why budget_projection is null (BC2/BC3): "no_budgets" (the chart is as
    # it always was), "no_payday" (ask for one) or "unavailable" (it failed;
    # BC8 says so, the rest of the forecast is untouched); null when it's there.
    budget_projection_reason: Literal["no_budgets", "no_payday", "unavailable"] | None = None


class BudgetLinePoint(BaseModel):
    date: date
    balance: Decimal


class BudgetProjection(BaseModel):
    """The payday strip and the dotted line (T-09-14, the owner's rule). The
    balances are on the day before `payday`, before the pay."""

    payday: date
    scheduled_balance: Decimal      # the solid line: bills and plans only
    after_budgets_balance: Decimal  # less what's left of the budgets this cycle
    # The dotted line, one point per timeline day from today (on the solid
    # line) to the end of the horizon: this cycle less what's left, spread to
    # payday; each later cycle less the full total of the limits.
    series: list[BudgetLinePoint]
    # How much paid-back marks raised `left` this cycle (T-03-6): when above 0,
    # the chart says why the dotted line sits lower. Excess and unbudgeted
    # marks move nothing, so they count nothing here.
    left_raised_by_marks: Decimal = Decimal(0)


class CategorySlice(BaseModel):
    category: str
    total: Decimal
    count: int
    # Category paid-back marks netted here (T-03-4): the drill's reference row.
    paid_back_by_others: Decimal = Decimal(0)


class PaidBackExcessSlice(BaseModel):
    """Marked against a category beyond what it spent in the range: never income."""

    category: str
    amount: Decimal


class MerchantSlice(BaseModel):
    merchant: str
    total: Decimal


class MoneyOutComposition(BaseModel):
    """What makes up the money-out figure — so exclusions are named, not hidden."""

    card_repayments: Decimal
    transfers: Decimal
    commitments: Decimal
    other: Decimal


class SpendingResponse(BaseModel):
    # 'money_out' (default): cash that actually left your bank accounts,
    # reconciles to a statement. 'purchases': spend booked at purchase time.
    lens: str = "money_out"
    period: str
    period_start: date
    period_end: date
    total_spent: Decimal
    # Purchases-lens split (0 under the money-out lens).
    charged_to_credit: Decimal
    paid_from_cash: Decimal
    # Money-out-lens breakdown (null under the purchases lens).
    composition: MoneyOutComposition | None = None
    by_category: list[CategorySlice]
    top_merchants: list[MerchantSlice]
    # Purchases lens, no account or kind filter (T-03-4): category paid-back
    # marks taken off, so total = card + cash - paid_back_by_others.
    paid_back_by_others: Decimal = Decimal(0)
    paid_back_excess: list[PaidBackExcessSlice] = []


class SpendingTransaction(BaseModel):
    """One transaction behind a spending figure (drill-down)."""

    id: str
    date: date
    description: str
    merchant: str | None
    amount: Decimal
    category: str
    account: str
    kind: str  # cash | credit
    # Paid-back marks on this spend, and what it counts as after them (T-03-4).
    paid_back: Decimal = Decimal(0)
    counted: Decimal | None = None


class MonthSpend(BaseModel):
    month: str  # "YYYY-MM"
    total: Decimal
    charged_to_credit: Decimal
    paid_from_cash: Decimal
    # Category paid-back marks by credit month, floored per category (T-03-4).
    paid_back_by_others: Decimal = Decimal(0)


class SpendingTrendResponse(BaseModel):
    months: list[MonthSpend]


class PlannedItemCreate(BaseModel):
    name: WebLabel
    direction: Literal["income", "expense"] = "expense"
    kind: Literal["one_off", "recurring", "installment_plan"]
    start_date: date
    amount: WebAmount | None = None
    cadence: WebCadence | None = None
    interval_days: IntervalDays | None = None
    interval_months: IntervalMonths | None = None
    end_date: date | None = None
    total_amount: WebAmount | None = None
    installments: int | None = Field(default=None, ge=1, le=120)
    apr: Annotated[Decimal, Field(ge=0, le=100)] | None = None
    fee_amount: WebFee | None = None
    account_id: uuid.UUID | None = None
    # Pays a credit card: counts once with the projected card bills (T-12-4a).
    is_card_payment: StrictBool = False


class PlannedItemFlags(BaseModel):
    """PATCH /analytics/planned-items/{id}: the user's card-payment tick."""

    model_config = ConfigDict(extra="forbid")

    is_card_payment: StrictBool


class PlannedItemResponse(BaseModel):
    id: uuid.UUID
    name: str
    direction: str
    kind: str
    start_date: date
    amount: Decimal | None
    cadence: str | None
    interval_days: int | None
    interval_months: int | None
    end_date: date | None
    total_amount: Decimal | None
    installments: int | None
    apr: Decimal | None
    fee_amount: Decimal | None
    account_id: uuid.UUID | None
    source_transaction_id: uuid.UUID | None = None
    active: bool
    is_card_payment: bool = False
    # Flagged and in a pay window with projected card bills (T-12-4b): the
    # row's "Overlaps card bills" chip.
    card_payment_overlap: bool = False
    created_via: str = "web"
    # One-off items: the transaction that paid it (it then drops out of the
    # forecast and safe-to-spend), and whether expected income is late (T-08-7).
    matched_transaction_id: uuid.UUID | None = None
    late: bool = False
    overdue: bool = False  # a one-off expense >3 days past its date, not seen paid (still counted)
    # The latest change Claude made to it that is still in effect (ux A3).
    changed_by_claude: "ClaudeMarker | None" = None

    model_config = ConfigDict(from_attributes=True)


class PlanFromTransaction(BaseModel):
    """Convert a purchase into a payment plan: pay `monthly_amount` for `months`."""

    transaction_id: uuid.UUID
    months: int = Field(ge=1, le=120)
    monthly_amount: Decimal = Field(gt=0)
    start_date: date


class RepaymentScheduleItemCreate(BaseModel):
    """A single scheduled credit-card repayment (for the `scheduled` strategy)."""

    due_date: date
    amount: Decimal = Field(gt=0)


class RepaymentScheduleItemResponse(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    due_date: date
    amount: Decimal

    model_config = ConfigDict(from_attributes=True)


# --- Planning writes (Claude over MCP) ---


class PlanningWriteRequest(BaseModel):
    """Base for every planning write route's body (T-08-3b).

    Unknown keys are refused (no mass assignment: `user_id`, `source`,
    `match_key`… can never be set this way). `dry_run` defaults to true and
    must be a JSON boolean, so a "false" string can't slip through.
    """

    model_config = ConfigDict(extra="forbid")

    dry_run: StrictBool = True
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")


class ClaudeRuleUpdateRequest(PlanningWriteRequest):
    """POST /planning/rules/{id}/update: Claude's edit to an existing rule.

    Only the rule's matching fields; a field left out is unchanged. counts_as
    is clearable: an explicit null removes the reclassification. Every other
    field is required on the rule, so null is refused (422), and pattern and
    category are stripped before their length checks, so a blank one is too.
    The owner, pack and source can't be sent (extra="forbid" on the base).
    """

    pattern: str | None = Field(default=None, min_length=1, max_length=200)
    match_type: str | None = Field(default=None, pattern="^(exact|contains|regex)$")
    match_field: str | None = Field(default=None, pattern="^(any|merchant|description)$")
    category: str | None = Field(default=None, min_length=1, max_length=100)
    counts_as: str | None = Field(default=None, pattern="^(spending|transfer|card_payment)$")
    enabled: StrictBool | None = None

    REQUIRED_ON_RULE: ClassVar[frozenset[str]] = frozenset({"pattern", "match_type", "match_field", "category", "enabled"})

    @field_validator("pattern", "category", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _no_nulls_but_counts_as(self):
        nulled = sorted(f for f in self.model_fields_set & self.REQUIRED_ON_RULE if getattr(self, f) is None)
        if nulled:
            raise ValueError(f"These can't be cleared: {', '.join(nulled)}")
        return self


class AuditChange(BaseModel):
    field: str
    before: str | bool | int | None
    after: str | bool | int | None


class AuditEntryResponse(BaseModel):
    """One write Claude made, for the "Changes made by Claude" screen."""

    id: uuid.UUID
    created_at: datetime
    tool: str
    batch_id: uuid.UUID | None
    client_name: str | None  # from the grant stored on the row, cleaned
    connection_created_at: datetime | None
    target_kind: str
    target_id: uuid.UUID
    target_label: str
    changes: list[AuditChange]
    undone_at: datetime | None
    # D4/D5 (T-08-20, T-08-21b): "pending" / "kept" for a Claude change that
    # would make the figures look better; null when it doesn't apply.
    # keep_kind: "income" or "expense_cut", null when keep is.
    keep: str | None = None
    keep_kind: str | None = None
    kept_at: datetime | None = None


class AuditPage(BaseModel):
    items: list[AuditEntryResponse]
    next_cursor: uuid.UUID | None


class ClaudeMarker(BaseModel):
    """Points at the audit row of Claude's latest, not-undone change to an item."""

    audit_id: uuid.UUID
    at: datetime


PlannedItemResponse.model_rebuild()
ForecastResponse.model_rebuild()
CommitmentResponse.model_rebuild()

PLANNED_EVENT_MAX_AMOUNT = Decimal("1000000")


def _refuse_float(value):
    # A JSON float can't hold money exactly: send "12.50" (or an integer).
    if isinstance(value, (float, bool)):
        raise ValueError("amount must be a string like \"12.50\", not a float")
    return value


# The bounds every amount Claude writes shares (T-08-6, T-08-9): more than 0,
# at most 1,000,000, at most 2 decimal places, never a JSON float.
PlanningAmount = Annotated[
    Decimal, Field(gt=0, le=PLANNED_EVENT_MAX_AMOUNT, decimal_places=2), BeforeValidator(_refuse_float)
]


class AddPlannedEventRequest(PlanningWriteRequest):
    """Claude adds a one-off planned event (T-08-6). Bounded, so a model
    can't record an absurd amount or a date decades away."""

    name: str = Field(min_length=1, max_length=100)
    amount: PlanningAmount
    date: date
    direction: Literal["income", "expense"]
    account_id: uuid.UUID | None = None

    @field_validator("name")
    @classmethod
    def _visible_name(cls, value: str) -> str:
        from app.core.display_text import has_hidden_characters

        if has_hidden_characters(value) or not value.strip():
            raise ValueError("name must be visible text, without control or invisible characters")
        return value.strip()

    @field_validator("date")
    @classmethod
    def _date_in_range(cls, value: date) -> date:
        from datetime import timedelta

        today = uk_today()
        if not today - timedelta(days=30) <= value <= _add_years(today, 5):
            raise ValueError("date must be within the last 30 days or the next 5 years")
        return value


def _add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February
        return day.replace(year=day.year + years, day=28)


class RemovePlannedEventRequest(PlanningWriteRequest):
    pass


class PlannedEventItem(BaseModel):
    id: uuid.UUID
    name: str
    direction: str
    kind: str
    start_date: date
    amount: Decimal | None
    account_id: uuid.UUID | None
    created_via: str
    matched_transaction_id: uuid.UUID | None = None
    late: bool = False
    overdue: bool = False
    changed_by_claude: ClaudeMarker | None = None

    model_config = ConfigDict(from_attributes=True)


class PlannedEventList(BaseModel):
    items: list[PlannedEventItem]
    truncated: bool
# --- Commitment writes over MCP (T-08-9) ---

CommitmentCadenceName = Literal["weekly", "monthly", "every_n_months", "custom_days"]

class UpdateCommitmentRequest(PlanningWriteRequest):
    """What Claude may change on a commitment. Anything not listed (direction,
    match_key, source, is_payday, user_id…) is refused by `extra="forbid"`.
    A field left out is left alone; `card_account_id: null` is an explicit
    "no card"."""

    label: str | None = Field(default=None, min_length=1, max_length=100)
    amount: PlanningAmount | None = None
    cadence: CommitmentCadenceName | None = None
    interval_days: int | None = Field(default=None, ge=1, le=366)
    interval_months: int | None = Field(default=None, ge=1, le=24)
    next_date: date | None = None
    # Only confirming: suggested is never set over MCP, and dismissing has its own tool.
    status: Literal["confirmed"] | None = None
    card_account_id: uuid.UUID | None = None
    # Shared by the steps of one change (e.g. a merge: dismiss one, update the other).
    batch_id: uuid.UUID | None = None

    @field_validator("label")
    @classmethod
    def _visible_label(cls, v: str | None) -> str | None:
        if v is not None and (not v.strip() or has_hidden_characters(v)):
            raise ValueError("must be visible text without control or hidden characters")
        return v

    @field_validator("next_date")
    @classmethod
    def _date_window(cls, v: date | None) -> date | None:
        if v is not None:
            today = uk_today()
            # Never in the past (sec on #121): a past date would be rolled on
            # by sync, and there's no legitimate reason for Claude to set one.
            if not today <= v <= _add_years(today, 5):
                raise ValueError("must be from today to five years ahead")
        return v

    @model_validator(mode="after")
    def _something_and_complete(self) -> "UpdateCommitmentRequest":
        changes = self.model_fields_set - {"dry_run", "idempotency_key", "batch_id"}
        if not changes:
            raise ValueError("nothing to change")
        if self.cadence == "every_n_months" and self.interval_months is None:
            raise ValueError("every_n_months needs interval_months")
        if self.cadence == "custom_days" and self.interval_days is None:
            raise ValueError("custom_days needs interval_days")
        return self


class DismissCommitmentRequest(PlanningWriteRequest):
    batch_id: uuid.UUID | None = None
