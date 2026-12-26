# Transactions

A filterable, paginated list that reconciles with the spending figures,
dropdown facets, an exact merchant/description search for Claude, and
per-transaction edits (category, sub-category, "counts as").

## Code

**API** (`api/app/routers/banking.py`):

| Route | Auth | Notes |
|---|---|---|
| `GET /api/v1/banking/transactions` | `CurrentUserOrMcpRead` | Sorted by date with only account, date, type or category filters, it counts and pages in SQL and decrypts the page plus the rows within three days of it (for transfer pairs); any other filter, or sorting by amount, reads the whole range and filters in Python (encrypted columns). Equal dates are ordered by id. `page_size` up to 5,000 for the web app (the CSV export), 100 for Claude. Adds computed `excluded_reason`, `is_commitment`, `is_financed`, and the paid-back fields (`paid_back_amount` on debits, `paid_back_marks` on both sides; see [paid-back.md](paid-back.md)). `kind` = spend, cash, credit, money_out. |
| `POST /api/v1/banking/transactions/search` | `CurrentUserOrMcpRead` | 10/min per user, one at a time, capped window. |
| `GET /api/v1/banking/transactions/facets` | `CurrentUser` | 120/min per user. Every category and merchant (an empty merchant falls back to the description). Reads in batches and decrypts one name per row. |
| `PATCH /api/v1/banking/transactions/{transaction_id}` | `CurrentUser` | `category` learns a rule (`learn_and_apply`); null or "" clears it and forgets the rule (T-12-12); category/subcategory up to 100 visible characters (422); `counts_as` sets a locked override. |
| `POST /api/v1/banking/transactions/category` | `CurrentUser` | One `category` (null or "" clears) on 1 to 1,000 `transaction_ids`: the same result as a PATCH each, in one database transaction and one read of the ledger. All or nothing: any foreign or unknown id is a 404 and nothing changes. 30/min per user. |

**Tables**: `transactions` (encrypted `amount`, `description`,
`merchant_name`; plaintext `category`, `subcategory`, locks, dates). A
migration backup table `category_backfill_t08_1` exists (not ORM-mapped).

**Services**: `services/transaction_search.py`,
`services/categorization.py`, `services/analytics/spending.py`
(`classify_noise`, `financed_transaction_ids`).

**UI**: `SpendingPage` (list, CSV export through `lib/ledgerExport.ts`, which
saves a file only when every row arrived, facets: loaded by `useFacets` when
Filters, the bulk category bar or a transaction opens, with Try again if that
fails, and bulk category, whose errors come from `lib/bulkCategory.ts`: a
refusal says nothing was changed, a lost connection says it couldn't be
confirmed),
`TransactionDetailSheet` (edits, mark recurring, pay on finance, and its
"Paid back" section, `PaidBackSection`: each mark Claude made with its
marker and Undo, the credit's unmarked part or the spend's "£110.00 of
£200.00 paid back. Counts as £90.00."; see [paid-back.md](paid-back.md)). `/transactions` redirects
to `/insights`.

**MCP**: `recent_transactions`, `search_transactions`.

**Tests**: `api/tests/integration/test_transactions_endpoint.py`,
`test_transactions_paging.py`, `test_transaction_facets.py`,
`test_transaction_search.py`, `test_transaction_search_cost.py`,
`test_provider_category_endpoints.py`, `test_bulk_category.py`;
`api/tests/unit/test_transaction_search_window.py`, `test_counts_as.py`,
`test_transfer_category.py`; `api/mcp/tests/test_search_transactions.py`;
UI `ui/src/lib/ledgerExport.test.ts`, `ui/src/lib/facetsLoad.test.ts`,
`SpendingPage.test.tsx` (typing, ticking or opening a row redraws only what
changed; Clear all drops text not yet searched).

## Touchpoints

| # | Answer |
|---|---|
| 1 Tables | `transactions`. |
| 2 Purge | Yes. |
| 3 Deletion | Cascade via `accounts`. |
| 4 Demo mode | List and facets served from the one sample ledger; edits blocked. |
| 5 Ownership | List `account_id` is AND-ed with the user's accounts (read). PATCH and the bulk category route join `Account` on user; the bulk route checks every id before writing. |
| 6 Scopes | List and search `finance:read`; facets and edits web only. |
| 7 Claude tools | `recent_transactions`, `search_transactions`. |
| 8 Audit | Edits are web only, not audited. |
| 9 Bank sync | New rows get `category_from_provider`, then `apply_rules`. |
| 10 Home | n/a (drill-down from Spending). |
| 11 UI routes | `/insights`, `/transactions` (redirect). |
| 12 Tests | listed above. |
| 13 Docs | this file. |
