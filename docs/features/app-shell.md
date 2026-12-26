# App shell, navigation and Home

Four tabs (Home, Cashflow, Spending, Wealth): a top nav at `lg+` and a
bottom tab bar below `lg`. Home only summarises; every figure on it is owned
by the tab its card links to. Rules, Claude's changes, privacy, demo mode,
password and account deletion live in the user menu.

## Routes (`ui/src/App.tsx`, all inside `Layout`)

| Path | Page | Signed in |
|---|---|---|
| `/` | `HomePage` (marketing landing, `AiAssistantSection`) | no |
| `/login` | `LoginPage` | no |
| `/register` | `RegisterPage` | no |
| `/forgot-password` | `ForgotPasswordPage` | no |
| `/reset-password` | `ResetPasswordPage` | no |
| `/privacy` | `PrivacyPage` (`BetaInfoPage.tsx`) | no |
| `/terms` | `TermsPage` (`BetaInfoPage.tsx`) | no |
| `/home` | `OverviewPage` (Home tab) | yes |
| `/dashboard` | `DashboardPage` (Cashflow tab) | yes |
| `/insights` | `SpendingPage` (Spending tab) | yes |
| `/networth` | `NetWorthPage` (Wealth tab) | yes |
| `/commitments` | `CommitmentsPage` (off Cashflow) | yes |
| `/rules` | `RulesPage` (user menu) | yes |
| `/changes` | `ChangesPage` (user menu) | yes |
| `/r/:code` | `ImportSharedPage` | yes |
| `/oauth/authorize` | `OAuthConsentPage` | yes |
| `/callback` | `CallbackPage` | yes |
| `/transactions` | redirect to `/insights` | n/a |
| `/*` (any other path) | `NotFoundPage` ("Page not found", the path as text, link to Home; T-12-12) | no |

There is no catch-all 404 route.

## Loading pages

Each page is its own download (`ui/src/lib/pages.ts`, through `lazyPage`), so a
first visit fetches the shell and one page. Import pages from `lib/pages`, not
from `pages/`: a direct import puts the page back in everyone's first download.
`ui/bundle.test.ts` builds the app and fails if a page, the charts, the
animation library or the sample account gets into the shell.

- **Prefetch** (`hooks/usePrefetchPages.ts`): Home downloads while someone is on
  the login or register page. Once signed in, the other tabs and then their
  sub-pages download one at a time, 1.5 s after the open page has its code, so
  switching tabs doesn't wait for the network. Off when the browser asks to save data.
- **A page's code won't download** (`lib/chunkRecovery.ts`), e.g. in a tab left
  open across a deploy. If the server has a newer build, the app reloads itself,
  at most once per tab in ten minutes. If text the user typed is on screen, it
  asks first. With no connection it says so and tries again when the
  connection is back. A failed prefetch does nothing.
- `PageLoading` holds the page's place; its spinner appears after 0.3 s.
- A reload keeps your scroll position (`lib/reloadScroll.ts`): the browser only
  does that itself when the page is there before loading ends.
- A new page also goes in the path map in `lib/pages.ts`, so a direct load asks
  for its code without waiting for the session check.

## Home (`OverviewPage`)

Asks for `/analytics/summary` alone, then for everything else as soon as it
answers (or after 300 ms), because the requests compete for the same API workers
(`lib/homeLoad.ts`). Safe to spend shows from the summary; each other part
fills when its own answer arrives. Until then it is a placeholder of the same
size, never £0 or an empty-state sentence. A failed request says so where its
figures would be, a request still waiting after 10 s says "Taking longer than
usual…" and a late answer still fills it. If the summary itself fails, Home
shows "Try again", never "Connect your first bank". One `role="status"` line
announces progress. `lib/homeSlots.ts` keeps two yes/no flags in this browser
(`localStorage` `home.slots`: was the banner there, was the budgets line there)
so their room is kept while they load. Home shows:

- **Cashflow card** → `/dashboard`: cash, safe to spend, payday, 30-day
  sparkline, next 3 upcoming items.
- **Spending card** → `/insights`: money out this month vs last, 6-month
  sparkline, top 3 categories, budgets "X of Y on pace".
- **Wealth card** → `/networth`: net worth and changes, 12-month sparkline,
  and "Total owed" (cards plus loans, the API's `total_owed`, hidden at £0;
  `lib/homeOwed.ts`). Coming up labels a card repayment "{card} bill" and a
  loan's linked bill "{lender} loan payment" (T-10-14d).
- "N recurring payments detected" banner → `/commitments`; first-run
  "Connect bank" panel.

A new feature that Home summarises must keep the figure owned by its tab and
must work in demo mode, because Home is the first page a demo shows.

## Shared pieces

`components/Layout.tsx` (nav, user menu, sync strip, demo chip),
`ProtectedRoute`, `PageLoading`, `AnnouncementBanner` (dismissible notice, per-version
`localStorage` key), `components/ui/*` (Toast, ConfirmDialog, Sheet,
InfoTip, Sparkline, AnimatedNumber), `copy/statExplainers.ts`,
design classes in `ui/src/index.css` (see `CLAUDE.md`).
`ui/scripts/visual-check.mjs` screenshots pages at four viewports.

## Touchpoints

| # | Answer |
|---|---|
| 1 Tables | none. |
| 2 Purge | n/a. |
| 3 Deletion | n/a. |
| 4 Demo mode | Every Home read is served. |
| 5 Ownership | n/a. |
| 6 Scopes | n/a. |
| 7 Claude tools | none. |
| 8 Audit | n/a. |
| 9 Bank sync | Sync strip in the header. |
| 10 Home | This feature. |
| 11 UI routes | All the above; a new page also goes in the nav or user menu and in `visual-check.mjs`. |
| 12 Tests | `OverviewPage.test.tsx`, `homeLoad.test.ts`, `homeSlots.test.ts`, `BetaInfoPage.test.tsx`, `returnPath.test.ts`, `ui/bundle.test.ts`, `chunkRecovery.test.ts`, `lazyPage.test.tsx`, `pages.test.ts`, `ui/devServer.test.ts`. |
| 13 Docs | `CLAUDE.md` "Navigation", `REDESIGN_PLAN.md`. |
