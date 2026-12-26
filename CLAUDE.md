# CLAUDE.md

Guidance for working in this repo. Keep it current when conventions change.

## What this is

A personal-finance app: connect UK banks via **TrueLayer** open banking, then
surface a trustworthy "safe to spend" figure, a balance forecast, spending
insight, commitments, and net worth. The deployed product is branded **nilu.**

- **Backend**: `api/` — Python 3.12, FastAPI, SQLAlchemy 2, PostgreSQL, Alembic.
- **Frontend**: `ui/` — React 18 + TypeScript + Vite + TailwindCSS, Recharts, GSAP.
- **Infra**: Docker Compose; production fronted by Caddy (auto-HTTPS). CI on push
  to `main` runs tests then deploys.

This repo is meant to be **clonable and deployable by anyone**. Never commit
personal infrastructure (domain, IPs, ssh aliases, account-specific values).
Those live in untracked `.env` / `.env.production` on the server. The product
name "nilu." in the UI is intentional; infra details are not.

The product is heading toward a **paid offering and possible FCA approval**, so
hold a high security bar — treat auth/crypto/banking/PII findings as
ship-blockers and prefer fail-closed designs. Don't claim regulatory status for
nilu. itself in UI/marketing (TrueLayer's FCA authorisation can be cited).

## Feature docs (read first, update in the same PR)

`docs/features/` maps every feature to its routes, tables, services, UI,
MCP tools and tests, and answers a **touchpoints checklist** for each (purge,
account deletion, demo mode, ownership, scopes, Claude tools and audit,
sync, Home, routes, tests). Before changing a feature, read its doc; before
adding one, walk the checklist in `docs/features/README.md` (budgets missed
demo mode that way). Update the doc in the same PR.
`.github/scripts/check_feature_docs.py` fails CI when a route, table, MCP
tool or UI route isn't in a feature doc, and `ui/src/lib/sampleCoverage.test.ts`
fails when a UI read isn't handled by demo mode. **Demo mode moves with
the feature (owner rule, 2026-10-15):** any change to what a screen shows
updates the sample account in the same PR, including derived fields (like
the forecast's `budget_projection`) and nudges, reconciled with the API's
rule; a new `KNOWN_DEMO_GAPS` entry needs the owner's OK. `docs/known-gaps.md` lists
open gaps; delete a line when you fix it.

## Layout

```
api/app/
  routers/      auth, banking, analytics, assets, liabilities, rules, health, oauth,
                audit, planning, commitment_writes, budgets, budget_writes
  services/     analytics/ (domain package: cadence, commitments, repayments,
                forecast, spending, net_worth, summary — analytics_service.py
                is a compatibility shim), truelayer, categorization,
                email_service
  engine/       new cashflow engine, not yet used by any route: plain arithmetic
                over accounts, transactions and plans, no database. Rules in
                ENGINE_DESIGN.md; one test per example in ENGINE_EXAMPLES.md.
                services/engine_reader.py reads today's tables into it, and
                GET /analytics/engine-check (web session only) shows both
                engines' answers side by side
  models/ schemas/ core/   (core: security.py = JWT+hashing, encryption.py = Fernet)
  migrations/   Alembic
  tests/        unit/ + integration/ (pytest)
api/mcp/        MCP server — its own image and deps; stdio locally, streamable
                HTTP when deployed at /mcp (bearer tokens verified by the API)
ui/src/
  pages/        the four tabs — OverviewPage (Home: one summary card per
                tab, each a link into it), DashboardPage (Cashflow),
                SpendingPage, NetWorthPage (Wealth = the balance sheet) —
                plus CommitmentsPage (sub-page off Cashflow), RulesPage
                (user menu), auth pages. HomePage is the marketing landing.
  components/   (components/ui = shared primitives incl. Toast/ConfirmDialog
                providers)  lib/ (format, cadence, assets)  types.ts
                services/api.ts  hooks/
  scripts/visual-check.mjs   browser screenshot harness (BASE_URL overridable)
```

The IA is four tabs (Home / Cashflow / Spending / Wealth); `REDESIGN_PLAN.md`
records the redesign and the still-open extensions (demo mode, theming).

## Commands

**Dev stack** (hot-reloads both api and ui via volume mounts):
```bash
docker compose up -d          # api :8000, ui :5173, db :5433 (host)
```

**API tests**:
```bash
docker compose --profile test build test   # REQUIRED after editing test/source —
docker compose --profile test run --rm test #   the test image COPIES source (no mount)
```
Skipping the rebuild silently runs stale tests (the count won't change). CI
always builds fresh, so this only bites locally.
The suite runs in parallel (`pytest -n auto`, pytest-xdist) on in-memory
SQLite, one database per worker process, so it needs no Postgres container.
CI splits it over three jobs (`TEST_SHARD=<index>/<total>`, `tests/shard.py`);
unset, as locally, everything runs.
Test ids must be the same in every worker: no `uuid4()` or set iteration in
`parametrize` arguments. conftest lowers bcrypt/Argon2id cost for speed;
`tests/unit/test_kdf_cost.py` pins the production parameters.

**Warm local setup** (for many checkouts or git worktrees; local only, CI
and production never run it):
```bash
# from the checkout root
scripts/dev-env.sh                  # ~1 s once warm: links api/.venv, starts Postgres, writes .env.dev-db
scripts/dev-env.sh drop             # before removing the worktree (or: drop <its absolute path>)
# from api/
.venv/bin/pytest tests -n auto      # the suite, no image build
set -a; . ../.env.dev-db; set +a    # DATABASE_URL for alembic / uvicorn
```
One Python 3.12 venv per hash of `api/requirements.txt` is shared by every
checkout (rebuilt once when the file changes), and one Postgres container
(`nilu-dev-postgres`, `127.0.0.1:55436` only, generated local password) gives
each checkout its own database for migration checks (`alembic upgrade head`,
`downgrade -1`, `upgrade head`) and the dev API. The test suite itself stays
on SQLite. Shared state lives in `$NILU_DEV_HOME` (default
`~/.cache/nilu-dev`). **Never `pip install` into `api/.venv`**: it is shared by
every checkout. Change `api/requirements.txt` instead, which gets a venv of
its own. `scripts/test-dev-env.sh` tests the script with stubs.

**MCP server tests** (own image, no db):
```bash
docker compose --profile test run --rm --build mcp-test
```

**Caddy config** (real Caddy image; validates `deploy/Caddyfile`, with and
without an extra static site, checks the served headers, and tests
`deploy/preflight-sites.sh`, which deploy.sh runs before `up`):
```bash
./deploy/test-caddy.sh
```

**Frontend**:
```bash
cd ui
npm run build    # tsc && vite build — run before merging
npm run lint     # eslint, --max-warnings 0
npm run dev      # 127.0.0.1 only; VITE_DEV_LAN=1 npm run dev to test from a phone on your LAN
```
The Docker dev stack publishes the UI, API and Postgres on `127.0.0.1` only
(5173, 8000, 5433), for the same reason.

**CI wiring**: every GitHub Action is pinned to a commit SHA, and
`.github/workflows/audit.yml` runs weekly and on demand: `npm audit --json`
(dev dependencies included) through `.github/scripts/npm_audit_gate.py`,
which fails on any high/critical advisory, and `pip-audit` on the API's and
MCP server's requirements. `.github/audit-ignore.txt` lists the exceptions
sec has documented (`<ID> review-by:<date> <reason>`; an expired entry fails
the audit). `.github/scripts/check_workflows.py` enforces all of this
(self-tested by `test_check_workflows.py`; `test_audit_gate.py` covers the
gate and the ignore list; both run in `test.yml`). Pin new actions the same way.
`check_privacy_copy.py` (self-tested by `test_check_privacy_copy.py`, also in
`test.yml`) keeps the privacy page's unencrypted-fields list in step with
`api/app/core/privacy_plaintext.py`, which `tests/unit/test_privacy_plaintext.py`
checks against the models.
On a PR, `test.yml` skips jobs whose files didn't change (a path filter);
called from `deploy.yml`, every job runs. Its `required` job is the single
status to look at: it passes only if every job passed or, on a PR, was
skipped as unaffected. A new job must be added to its `needs`
(check_workflows.py enforces this).

**Waiting for CI or a deploy** (instead of `sleep` loops or `gh run watch`):
```bash
scripts/wait-ci.sh pr 123     # the PR's current head; exits at the first failure
scripts/wait-ci.sh deploy     # origin/main's deploy, matched by commit
```
Agents: run it in the background and carry on with other work.

**Visual / mobile check** (dev server must be running):
```bash
cd ui && node scripts/visual-check.mjs   # screenshots every page × 4 viewports
node scripts/visual-check.mjs plan mobile      # one check at one size, ~4 s: use this while iterating
node scripts/visual-check.mjs plan 320x700     # any other size, no need to edit the script
```
It mocks the API and reports console errors and any HTTP ≥400. Use it to verify
UI changes and mobile/iPad layout; screenshots land in `/tmp/ui-shots/`. For a
quick overflow check, navigate a page and compare `document.documentElement
.scrollWidth` to `clientWidth`.

## Gotchas (these have bitten us)

- **Migrations run only at container boot** (`alembic upgrade head` in the api
  command). Code hot-reloads from the mount, so the running code can get *ahead*
  of the schema after you pull new migrations → `UndefinedColumn` 500s. Fix:
  `docker compose restart api` (or `docker exec finance_api alembic upgrade head`).
- **Migrations are additive** (expand first, contract in a later release), so
  the previous release still runs on the new schema. Every migration has a
  working `downgrade()`, and a data migration copies the old values into a
  backup table first. Rolling back a release that added a migration means
  `alembic downgrade` on the server *before* merging the revert; see
  DEPLOY.md "Rollback".
- **Decimal-as-string**: money fields arrive from the API as strings. Coerce with
  `Number(...)` before arithmetic in the UI.
- **Mobile grid overflow**: a bare `grid md:grid-cols-2` gives mobile an *implicit
  auto* track that sizes to max-content and overflows (truncate can't shrink it).
  Always set an explicit base column — `grid grid-cols-1 md:grid-cols-2` — so the
  track is `minmax(0,1fr)`. For truncating flex children, add `min-w-0` to the
  growing item and `shrink-0` to siblings that must keep their width.
- **Credit-card sign differs by provider** (Amex owed = positive, Monzo owed =
  negative). `Account.current_balance` stays raw (it is encrypted, so it can't
  be migrated); read money owed only through
  `app/services/balance_sign.credit_owed`. Positive = owed, negative = card in
  credit. Unverified providers fall back to `abs()` (never hide a debt); add a
  provider to a sign list only once its sign is observed on real data.
- **"Today" is the UK day** (T-11-9): take the date from
  `app.core.clock.uk_today()` (or `analytics.common._today()`, which calls
  it), never `date.today()` or a UTC `.date()`: between 00:00 and 01:00 BST
  UTC is still on yesterday, which moved payday and bills.
  `tests/unit/test_uk_today.py` scans services, routers and schemas, and
  `api/mcp/tests/test_no_server_clock_day.py` the MCP server, for them. Timestamps stay UTC.
- **Client IP behind Caddy**: the auth rate limits key on `request.client.host`,
  which is only the real caller because prod uvicorn runs with
  `--forwarded-allow-ips` set to Caddy's pinned address on the `edge` network
  (`docker-compose.prod.yml`). Drop that flag, or move Caddy off its fixed IP,
  and every user shares one login budget (a lockout DoS). Never set it to `*`,
  and never read `X-Forwarded-For` in app code.

## Conventions

- **Design system**: dark "ink + mint" theme. Reusable classes live in
  `ui/src/index.css` (`.card`, `.card-pad`, `.btn-primary`, `.btn-ghost`,
  `.input`, `.label`, `.chip-*`, `.seg`/`.seg-active`, `.modal-backdrop`/
  `.modal-panel`, `.banner-ok`/`.banner-err`, `.stat-figure`, `.tnum`). Use them
  rather than re-styling. Colors: `accent` (mint) positive, `neg` (rose), `warn`
  (amber for credit), `pos` (green income). Fonts: Inter (body), Space Grotesk
  (`font-display`). Charts use Recharts; motion uses GSAP and must respect
  `prefers-reduced-motion`.
- **Navigation**: four tabs (Home / Cashflow / Spending / Wealth) — desktop
  top-nav at `lg+`; below `lg` (phones *and* iPad portrait) a bottom tab bar.
  Keep that breakpoint consistent. Login lands on Home (`/home`); Home only
  summarises — every figure it shows is owned by the tab its card links to.
  Rules and account management live in the user menu; commitments management
  is a sub-page off Cashflow.
- **Account ids in requests**: any account id a route accepts (path or body,
  e.g. `account_id`, `pay_from_account_id`) goes through `core/ownership.py`
  (`owned_account` / `require_owned_account_ids`) before anything is written;
  foreign and unknown ids both get 404. `tests/integration/test_account_ownership.py`
  walks `app.routes` and fails on a write route with an `*account_id` input that
  has no ownership case, so add one when you add such a route. Both match the
  singular `*account_id` suffix only: name new fields that way (not
  `account_ids` / `accountId`), or extend both.
- **Auth/security**: every API endpoint filters by `current_user` (no IDOR). JWTs
  carry a `typ` claim — `access`, `pwd_reset`, `oauth_state` — and
  `decode_access_token` rejects anything that isn't `access`, so reset/oauth
  tokens can't be replayed as bearer credentials. Passwords are bcrypt. Never
  log secrets or token-bearing URLs (the no-SMTP email fallback only echoes the
  body in non-live mode).
- **Per-user encryption** (`core/user_crypto.py` + `core/encryption.py`):
  transaction text/amounts, account details, and bank tokens are encrypted with
  a per-user DEK the server only holds during a session (Argon2id password-
  wrapped at rest; the JWT `dk` claim carries it, server-Fernet-encrypted, into
  a request contextvar). Consequences to respect: no SQL filtering/aggregation
  on encrypted columns (compute in Python); no background jobs can read bank
  data (sync happens at login/on demand); loading another user's row through an
  un-scoped query raises `InvalidToken` — always scope queries by user; a
  missing session key raises `DEKUnavailableError` → 401 (fail closed).
  Recovery codes are shown once; password reset without one purges, by
  design, every row encrypted under the old key (`services/key_loss_purge.py`:
  bank data, commitments, planned events, budgets, rules and packs, assets, liabilities, Claude's
  change history) and revokes MCP grants. A new table with a `UserEncrypted*`
  column fails `tests/integration/test_reset_purge.py` until the purge
  deletes it.
- **Remote MCP / OAuth** (`services/oauth.py`, `core/oauth_tokens.py`): the API
  is the OAuth 2.1 server for the MCP server at `/mcp`. MCP tokens are `typ:
  mcp_access`, audience-bound, scoped (`finance:read`, `finance:rules.write`,
  `finance:planning.write`, `finance:sync`, `finance:budgets.write`, `finance:rules.edit`,
  `finance:repayments.write`), and checked against their grant
  on every use. `finance:sync` (`CurrentUserOrMcpSync`) opens only
  `POST /banking/sync`: rate limited per user (`SYNC_COOLDOWN_SECONDS`, one at a
  time), per-connection status only, never error text.
  **Routes are web-only by default**: a route the MCP tools need opts in by
  typing its user as `CurrentUserOrMcpRead` / `CurrentUserOrMcpRulesWrite`
  instead of `CurrentUser`. Planning write routes take `PlanningWriter`
  (`core/planning_write.py`): it returns a `Caller` (user + verified
  `grant_id`/`client_id`; record those, never request values) and applies the
  per-user write and dry-run rate limits. `dry_run` must be a JSON body field
  (even on a DELETE): a request without a body counts against the write budget.
  Budget writes (`routers/budget_writes.py`) take `BudgetsWriter` instead
  (`finance:budgets.write`, the same per-user limits); rule edits
  (`routers/rule_writes.py`) take `RulesEditor` (`finance:rules.edit`); paid-back marks
  (`routers/repayment_writes.py`) take `RepaymentsWriter` (`finance:repayments.write`); `set_budgets` uses
  `run_batch` (one transaction, one audit row per budget, a shared batch id).
  Such routes call `services/planning_writes.run_write` (dry_run in a
  savepoint, DB idempotency, encrypted append-only `audit_entries` row); add a
  target's allow-listed fields to `TARGETS` there. `GET /audit` and
  `POST /audit/{id}/undo` are web-session only (`CurrentUser`) and must stay so.
  Keep that allowlist minimal and never add auth, banking-connection or
  account-management routes. The user's DEK is wrapped under the
  auth code, then under each rotating refresh token (never stored usable).

## Workflow

Branch → PR → squash-merge to `main`. **Pushing to `main` auto-deploys** via
`.github/workflows/deploy.yml` (runs API tests, then `deploy/deploy.sh` over
SSH). Don't run `deploy/deploy.sh` by hand. It refuses a dirty tree (untracked
files included) and dumps the database before a migrating deploy; the deploy
scripts are tested by `./deploy/test-deploy.sh` (no Docker needed, runs in
CI). End commit messages and PR bodies with the standard Claude Code
co-author / attribution lines.
