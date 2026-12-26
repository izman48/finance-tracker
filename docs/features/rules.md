# Categorisation and rules

Turns transactions into categories. Provider data gives a safe start
(Transfers, Income); user rules (pattern → category, optional "counts as")
do the rest. Rules are grouped in packs that can be switched off, shared by
link and imported. Hand-categorising a transaction learns a rule. Claude can
create a whole pack in one call, and, with its own scope, edit or switch off
one existing rule (previewed, audited, undoable).

## Code

**API** (`api/app/routers/rules.py`):

| Route | Auth |
|---|---|
| `GET /api/v1/rules` | `CurrentUserOrMcpRead` |
| `POST /api/v1/rules` | `CurrentUser` (does not auto-apply) |
| `PATCH /api/v1/rules/{rule_id}` | `CurrentUser` |
| `DELETE /api/v1/rules/{rule_id}` | `CurrentUser` |
| `POST /api/v1/rules/preview` | `CurrentUserOrMcpRead`; per-user limit (`rules-preview`, T-12-10b) |
| `GET /api/v1/rules/impact` | `CurrentUserOrMcpRead` (shadowed and dead rules, gaps); per-user limit (`rules-impact`) |
| `POST /api/v1/rules/apply` | `CurrentUser` |
| `POST /api/v1/rules/packs` | `CurrentUser` |
| `POST /api/v1/rules/packs/bulk` | `CurrentUserOrMcpRulesWrite` (up to 200 rules, validated first) |
| `PATCH /api/v1/rules/packs/{pack_id}` | `CurrentUser` |
| `DELETE /api/v1/rules/packs/{pack_id}` | `CurrentUser` |
| `POST /api/v1/rules/packs/{pack_id}/share` | `CurrentUser` (plaintext `share_snapshot`) |
| `DELETE /api/v1/rules/packs/{pack_id}/share` | `CurrentUser` |
| `GET /api/v1/rules/shared/{share_code}` | `CurrentUser` (any user); `shared-lookup` limit per user (T-12-10b) |
| `POST /api/v1/rules/import` | `CurrentUser` (re-encrypted under the importer's key); same lookup limit; every snapshot pattern re-validated, one bad one refuses the import (400) |
| `POST /api/v1/planning/rules/{rule_id}/update` | `RulesEditor` (`finance:rules.edit`; `routers/rule_writes.py`): Claude's edit to one existing rule through the write framework (dry run by default, idempotency, audit row `target_kind: "rule"`, undo). Only `TARGETS["rule"]` fields change; switching off is `enabled: false`, never a delete. The pattern is validated under the match type it will run with. An applied edit re-runs the rules over history in the same transaction (`recategorize_all`), and a dry run does the same inside its savepoint, so `transactions_recategorized` is the real count in the preview too. An edit may recategorise at most `RECATEGORISE_CAP` (5,000) transactions, which bounds the undo record (T-16-3): over it, the preview returns `over_cap: true` with the count, and apply is a 409 with fixed text pointing to the Rules page, rolling back the rule, categories, audit row and idempotency key. The web Rules page is not capped. The audit row records each changed transaction's category before and after (encrypted `side_effects`); undo puts back those still unlocked and still carrying the edit's category, clears those the edited rule set on transactions synced since (`set_by_rule_since`), then re-runs the rules (`restore_categories`) |

**Tables**: `rule_packs` (plaintext, including the share snapshot),
`category_rules` (encrypted `pattern`).

**Regex engine (T-12-10b)**: regex rules run on RE2 (`google-re2`), which
matches in linear time, so no pattern can stall a request. It differs from
Python's `re`: no back-references (`\1`), look-aheads or look-behinds
(`(?=…)`, `(?<!…)`), conditional groups or possessive/atomic groups; repeat
counts are capped at 1,000; `\b`, classes like `\d`/`\w`/`\s`, anchors,
alternation and lazy quantifiers work as in `re`. Matching is
case-insensitive. A new pattern using an unsupported feature is refused (create,
preview, bulk, import). A stored one is skipped when rules load (count-only
log) and `GET /api/v1/rules` marks it with `cant_run`, which the Rules page shows as
"This rule can't run" with the reason (sec-1 on #248). Demo mode shows no
rules, so there is nothing to mirror.

**Services**: `services/categorization.py`: `category_from_provider`,
`validate_pattern` (length cap; a regex must compile on RE2, the linear-time engine every regex rule runs on since T-12-10b, so no back-references, look-arounds or conditional groups; a stored regex RE2 can't run is skipped by `active_rules`, logging a count only), precedence (own beats imported; exact beats contains
beats regex; longer beats shorter), `apply_rules` (respects per-field locks),
`learn_and_apply` (one hand-set category) and `set_category` (many at once,
the ledger read once), one at a time per user (the user row, `FOR UPDATE`).
`apply_rules` and `rules/impact` match through `RuleIndex` (exact rules by
lookup, each distinct text tried once per run); it must give `_rule_matches`'
answers (`test_rule_index.py`) and holds decrypted text, so it never outlives
the request.

**UI**: `/rules` (`RulesPage`, user menu), `AddRuleModal` (also from
Spending), `ImportRulePackModal`, `/r/:code` (`ImportSharedPage`).

**MCP**: `rules`, `rule_impact`, `preview_rule`, `create_rule_pack`, `update_rule`.

Rules never clear a category they set before: `apply_rules` only overwrites
it when a rule matches. So switching a rule off (by Claude or in the app)
leaves past categories in place until another rule claims them, while an
unlocked `counts_as` is recomputed and cleared. Undoing Claude's
`update_rule` is the exception: it restores the categories that edit
changed, except ones set by hand or changed since. It also clears the
category on transactions synced after the edit that the edited rule set
(T-16-2), then the rules run again; one no restored rule matches is left
Uncategorised (a transfer shows as spending: overstated, never hidden).
There is no stored link from a transaction to the rule that set it: undo
re-matches (`set_by_rule_since`), counting a transaction only if it was
inserted after the edit (row `created_at`), isn't in the edit's record,
isn't locked, still has the rule's category, and the edited rule wins it.
Residual window (fails toward the old behaviour: the row keeps the edited
category): sync commits each account's new rows first and runs the rules
afterwards, and a row's `created_at` is the start of its account's database
transaction. A row whose account transaction started before the edit's audit
time, wasn't yet visible to the edit's backfill, and then got the edited
rule once the edit committed, is missed by the cut-off.

Pattern and match type go together (T-16-1): an edit to either records the
other as context (`TargetSpec.together`), so undo returns 409 "changed
since" if either changed afterwards, and the Changes page shows both, the
untouched one marked "(unchanged)". An undo that puts back the pattern or
match type also returns 409 ("Can't undo: the rule it would restore can't
run."), restoring nothing, when the restored pattern would not validate
under the restored match type; this covers audit rows written before the
context existed. Undos of other fields aren't checked.

**Tests**: `api/tests/integration/test_rules_bulk.py`, `test_rule_writes_api.py`,
`test_rules_impact.py`, `test_user_encryption.py`, `test_oauth.py`;
`api/tests/unit/test_rule_engine.py`, `test_rule_index.py`, `test_provider_category.py`,
`test_category_backfill_migration.py`.

## Touchpoints

| # | Answer |
|---|---|
| 1 Tables | `rule_packs`, `category_rules`. |
| 2 Purge | Yes, both (kills share links). |
| 3 Deletion | Cascade from `users`. |
| 4 Demo mode | `/rules` served empty. **Gap**: `/rules/shared/:param` in `KNOWN_DEMO_GAPS`. |
| 5 Ownership | n/a; packs and rules checked by owner. |
| 6 Scopes | Reads `finance:read`; bulk pack `finance:rules.write`; Claude's rule edit `finance:rules.edit` (its own consent box: rules.write's copy promises Claude can't edit existing rules); everything else web only. |
| 7 Claude tools | listed above (`api/mcp/tests/test_rule_tools.py`). |
| 8 Audit | `update_rule` is audited (`TARGETS["rule"]`) and undoable. **Gap**: `create_rule_pack` is not in `TARGETS`, so it has no Changes entry or undo. |
| 9 Bank sync | `apply_rules` runs on every new transaction. |
| 10 Home | n/a. |
| 11 UI routes | `/rules`, `/r/:code`. |
| 12 Tests | listed above. |
| 13 Docs | `api/mcp/README.md` rules policy. |
