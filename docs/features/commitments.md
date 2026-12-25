# Commitments (recurring bills and income)

Recurring income and bills, detected from history (at least 3 occurrences,
regular interval, not stale) or added by hand. The user confirms, dismisses,
edits, skips the next one or marks income as payday. Card-repayment
commitments are linked to their card so money counts once. Claude can update
or dismiss commitments; those changes are held until the user keeps them.

## Match keys

Detection groups payments by a key normalised from the description
(`_normalise_merchant`): pure digit runs, dates and tokens with a 6+ digit
reference are dropped; short mixed tokens (`O2`, `MONZO123`) are kept.
Two more rules (T-10-9): the bank's "ON dd MON" date phrase is dropped from
every descriptor, and PayPal's reference glued on with a second `*` is
dropped ("PAYPAL *SPOTIFY*P12A3B4 …" keys as `paypal spotify` every month).
The merchant after `PAYPAL *` always stays, digits and all, so "PAYPAL *O2 UK"
and "PAYPAL *7DIGITAL UK" never merge; other PayPal shapes key as before.
T-25-1: a trailing payment type is dropped (`_PAYMENT_TYPE_SUFFIXES`: STO,
FT, DDR, BGC, CPM, SO, DD, "FIRST DDR PAYMENT", "FIRST PAYMENT"), so rent
set up from "… FT" matches its "… STO" payments and a direct debit set up
from its first collection matches the later ones. Only whole trailing
words go, and never the last word ("DD SHOP" and a payee called "SO" keep
their names). Mark-as-recurring dedupes on `rule_match_keys` too, but reuses
a confirmed rule only when the amount is within the matcher bound (sec on #308).
Changing normalisation is a two-part change: `sync_suggestions` heals
detected rules from their label, and `rule_match_keys` (stored key, that key
re-normalised, a PayPal reference stored before T-10-9 healed, label key) is what dedupes detection and matches payments, so
a rule keyed under old rules is never suggested again.

## Category (T-24-2)

A commitment has no category of its own to set up: it is the category of its
most recent payment that `classify_purchase` matches to it, with that
commitment's own match keys (`services/commitment_category.py`,
`commitment_categories`). No matched payment means `category: null`. A
same-key payment that `classify_purchase` calls a transfer, card payoff or
payment-plan purchase is not a match. The lookup reads the user's own
transactions once, back 400 days (`WINDOW_DAYS`), for every commitment
together, so its query count does not grow with the number of commitments.
The category is returned exactly as stored (bank text, rules, Claude's rule
edits) and is compared by exact string only. `GET /api/v1/analytics/commitments`
and Claude's `commitments` tool return it.

## Which payments are a commitment's (T-19-1, T-25-1)

A merchant can bill one-off purchases under its subscription's descriptor,
so the key alone is not enough. `commitment_matcher` (built once per request
from confirmed rules) matches a transaction when its key matches and its
amount is within max(25%, GBP 5) of some commitment with that key;
`rule_for` names the rule (a key-only rule first, else the closest amount).
Rules with no amount, and rules linked to a holding or loan, match on the
key alone (an overpayment into the holding is not spending). Every consumer
uses it: the transactions list and search (`is_commitment`,
`exclude_commitments`), the Spending lenses, drill-down, trend and money-out
composition, budget spend and pace, a commitment's category (also matched
at its before-Claude amount while a Claude change is unkept), Plan's paid
list, paid-back views and candidates, and planned-event
matching (which also uses the before-Claude version of a bill while a Claude
change to it is unkept; see planned-events.md, T-20-1a). Income
lateness and Plan's money in use the same keys (`rule_match_keys`) with
their own tighter amount check (max(GBP 1, 2%), plus split payments). A
refund is a credit, so it never pays an expense commitment. A one-off outside the tolerance counts as
spending; so does a bill that grows past it until its amount is updated. A card-tied
"DD to card" rule is amount-checked too, so with commitments excluded and card
payments shown, a month far off its amount counts in money out (the safe side).
If any rule on a key matches on the key alone, every payment on that key does.

## Linked repayments (T-10-8)

A commitment that carries a liability's repayment (`Liability.linked_commitment_id`)
changes only through the liability. The web `PATCH`,
mark-as-recurring, Claude's `update_commitment` and `dismiss_commitment`
(dry run or not, nothing audited) and undoing an earlier Claude change
return 409 `linked_to_liability` for amount, cadence, interval, next date,
status and `card_account_id` (`services/linked_commitments.py`). Renaming
stays open, and so does the user's Skip: a payment made early leaves the
forecast and safe to spend while the loan's balance, schedule and `ends_on` stay as they
are. (Saving the loan on Wealth sets the next date from its schedule again, which
undoes a skip.) Only the loan's next payment can be skipped; a second Skip
before it falls due is 409. A linked repayment is never tied to a card: `link_card_commitments`
skips it (a lender named "American Express" is not an Amex repayment) and
`_card_ties` ignores any stored link, so a card's repayment can never replace
it in safe-to-spend. The list marks such rows `linked_liability: true`.

**Holding links (T-11-3b, ADR-002):** the link set is `commitment_links`
(one row per linked commitment, `UNIQUE(commitment_id)`, owner = an asset
or a liability, server-set `role`, `commitment_created`, `created_on`; FKs
`ON DELETE CASCADE`). Loans write their row beside
`linked_commitment_id`; `linked_commitments()` / `linked_commitment_ids()`
(`services/linked_commitments.py`) read the union, so every guard above
also covers a holding's contribution, skip included, which gets 409 `linked_to_holding`
("This payment follows your investment. Change it on Wealth, under
Investments.") and lists as `linked_holding: true`. A bill is linked to at
most one loan or holding (the unique constraint; a race is a 409).
Deleting the holding deletes its row in the same request, so the bill
becomes an ordinary one the user can edit or dismiss (D4).
`sync_suggestions` never suggests an expense with the same amount and
cadence as a linked repayment *and* a payment date within 3 days of it; an
unrelated bill of the same amount on another day is still suggested.

## Dates at month end

A payment on the 29th to 31st falls on the last day of a shorter month and
is back on its own day after it: 31 January, 28 February, 31 March. Dates
are always counted from one fixed date (`cadence.nth_date`), never from the
date before. `next_date` is moved on when it passes and by Skip, so when
February cuts it `CommitmentRule.move_to` keeps the day in `month_day`.
Choosing another date, on the web or through Claude, forgets it. Rows saved
before `month_day` existed have none, and it is never guessed.

## Card repayments in the list

A credit card's next repayment is not a commitment; it is worked out from the
card ([accounts.md](accounts.md)). It is listed with the regular expenses
(`components/cashflow/CardRepaymentRow.tsx`) with Skip, which calls
`POST /api/v1/analytics/accounts/{account_id}/repayments/skip`, and Settings,
which opens Wealth.

## Code

**API**:

| Route | Auth |
|---|---|
| `GET /api/v1/analytics/commitments` | `CurrentUserOrMcpRead`; runs `sync_suggestions` first (detection, re-keying, rolling dates), adds late, keep, Claude-marker and `category` fields. |
| `POST /api/v1/analytics/commitments` | `CurrentUser` (manual add; T-12-12 bounds: direction and cadence enums, label 1-100 visible characters, amount above £0 to £1,000,000 in pence, intervals bounded, match text up to 200; else 422) |
| `PATCH /api/v1/analytics/commitments/{commitment_id}` | `CurrentUser`; calls `record_user_edit`. Same bounds; status enum; a label is checked only when it changes (bank labels are sent back unchanged). |
| `POST /api/v1/analytics/commitments/{commitment_id}/skip` | `CurrentUser`; 409 for an investment's contribution. |
| `POST /api/v1/analytics/commitments/from-transaction` | `CurrentUser` |
| `POST /api/v1/planning/commitments/{commitment_id}/update` | `PlanningWriter` (Claude) |
| `POST /api/v1/planning/commitments/{commitment_id}/dismiss` | `PlanningWriter` (Claude) |

**Tables**: `commitment_rules` (encrypted `label`, `amount`, `match_key`;
plaintext status, cadence, `is_payday`, `card_account_id`,
`skipped_through`, `ends_on`). `ends_on` is the last date a commitment can
fall on (`cadence.commitment_occurrences` stops there); it is set for a
liability's linked repayment ([liabilities.md](liabilities.md)).
`month_day` is the day a payment is set for when a short month cut its
`next_date` (null otherwise; see "Dates at month end").

**Services**: `services/analytics/commitments.py` (`detect_recurring`,
`sync_suggestions`, `commitment_from_transaction`, `skip_commitment`, payday
helpers), `cadence.py`, `card_links.py`, `late_income.py`,
`services/claude_keep.py`, `services/planning_writes.py`,
`routers/commitment_writes.py`.

**UI**: `/commitments` (`CommitmentsPage`, sub-page off Cashflow),
`AddCommitmentModal`, `EditCommitmentModal`, `UpcomingLabel`,
`changes/KeepControls`, `changes/ClaudeMarker`, "mark recurring" in
`TransactionDetailSheet`; `lib/cadence.ts`, `lib/keep.ts`.

**MCP**: `commitments`, `update_commitment`, `dismiss_commitment`.

**Tests**: `api/tests/unit/test_commitment_dedupe.py`,
`test_paypal_match_key.py`, `test_paypal_commitments.py`, `test_commitment_matcher.py`,
`api/tests/integration/test_linked_commitment_guards.py`, `test_contribution_guards.py`,
`test_commitment_links.py`, `test_commitment_links_migration.py`, `test_card_link.py`,
`test_analytics_service.py`; `api/tests/integration/test_commitment_writes_api.py`,
`test_keep_commitment_api.py`, `test_card_link_api.py`,
`test_claude_payday_dismissal.py`, `test_claude_payday_window.py`,
`test_claude_income_timing.py`, `test_rename_null_match_key.py`,
`test_web_relabel_keeps_match_key.py`, `test_commitment_amount_match.py`; `api/mcp/tests/test_commitment_tools.py`;
UI `CardRepaymentRow.test.tsx`, `KeepControls.test.tsx`, `ClaudeMarker.test.tsx`, `keep.test.ts`.

## Touchpoints

| # | Answer |
|---|---|
| 1 Tables | `commitment_rules`; `commitment_links` (migration `c3e5a7b9d1f4`, backfills loan links; downgrade drops it). |
| 2 Purge | Yes; `commitment_links` first (no encrypted column; it references commitments, assets and liabilities). |
| 3 Deletion | Cascade from `users`; disconnecting a bank nulls `account_id`. |
| 4 Demo mode | Served (`commitmentsResponse`). |
| 5 Ownership | Yes for `account_id`, `card_account_id` and the planning update. |
| 6 Scopes | Read `finance:read`; Claude writes `finance:planning.write`. |
| 7 Claude tools | listed above. |
| 8 Audit | Yes, target `commitment`; keep and undo on the Changes page. |
| 9 Bank sync | Suggestions and card links refresh on the next GET, not during sync. |
| 10 Home | "N recurring payments detected" banner and upcoming items. Owned by Cashflow. |
| 11 UI routes | `/commitments`. |
| 12 Tests | listed above; no `CommitmentsPage` UI test. |
| 13 Docs | `api/mcp/README.md` (stale, see gaps). |
