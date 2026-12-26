import { memo, useCallback, useEffect, useState, type ReactNode, type Ref } from 'react'
import { bankLinkError } from '../lib/bankLink'
import { Link } from 'react-router-dom'
import { ChevronRight, PieChart, Plug, RefreshCw, Sparkles, TrendingUp, Wallet } from 'lucide-react'
import { analyticsAPI, bankingAPI, assetsAPI, budgetsAPI, liabilitiesAPI, NetWorthPosition } from '../services/api'
import { BankStatus, CashflowSummary, Commitment, PlannedItem } from '../types'
import { dataOf, isWaiting, loadInOrder, LOADING, type Part } from '../lib/homeLoad'
import { expectedSlots, rememberSlots, type Slots } from '../lib/homeSlots'
import { gbp0 as gbp, dateDayMonth, monthLabel, timeAgo, changeTone, signedGbp, signedPct } from '../lib/format'
import { buildUpcoming, upcomingAmount, upcomingShowsDate } from '../lib/upcoming'
import { homeUpcomingLabel, investmentsRow, loanLenders, owedRow } from '../lib/homeOwed'
import UpcomingLabel from '../components/UpcomingLabel'
import AnimatedNumber from '../components/ui/AnimatedNumber'
import SparklineChart, { SparkPoint } from '../components/ui/Sparkline'
import InfoTip from '../components/ui/InfoTip'
import { EXPLAIN } from '../copy/statExplainers'
import useReveal from '../components/ui/useReveal'
import { SafeToSpendNote } from '../components/changes/KeepControls'
import { homeBudgetLine } from '../lib/budgets'
import { cardsWithoutRepayment } from '../lib/credit'
import { RepaymentNotSetUpNotice } from '../components/card/RepaymentNotSetUp'

interface SpendingSnapshot {
  total: number
  topCategories: { category: string; total: number }[]
}

interface ForecastSnapshot {
  points: SparkPoint[]
  minBalance: number
  minDate: string
  breached: boolean
}

interface HomeData {
  summary: CashflowSummary
  bankStatus: BankStatus
  planned: PlannedItem[]
  // Lenders, so a loan's linked bill reads "{lender} loan payment".
  lenders: Map<string, string>
  spending: SpendingSnapshot
  // Same days of last month, for a like-for-like pace comparison.
  prevSpending: number
  budgetLine: ReturnType<typeof homeBudgetLine>
  position: NetWorthPosition
  // The three tab charts, in miniature: 30-day forecast, 6 months of
  // spending, 12 months of net worth.
  forecast: ForecastSnapshot
  trend: SparkPoint[]
  history: SparkPoint[]
  commitments: Commitment[]
}

/** Each source loads and fails on its own: a broken or slow one never holds
 *  back, or blanks, the others. */
export type HomeParts = { [K in keyof HomeData]: Part<HomeData[K]> }

// eslint-disable-next-line react-refresh/only-export-components -- the state OverviewView starts from
export const HOME_LOADING: HomeParts = {
  summary: LOADING, bankStatus: LOADING, planned: LOADING, lenders: LOADING, spending: LOADING, prevSpending: LOADING,
  budgetLine: LOADING, position: LOADING, forecast: LOADING, trend: LOADING, history: LOADING, commitments: LOADING,
}

// Parts arrive one by one; a chart redraws only when its own data changes.
const Sparkline = memo(SparklineChart)

const SLOW_TEXT = 'Taking longer than usual…'

function localIso(d: Date) {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

/** The requests, lightest first (they are sent in this order). */
function homeRequests(): { [K in keyof HomeData]: () => Promise<HomeData[K]> } {
  const now = new Date()
  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1)
  const prevStart = new Date(now.getFullYear(), now.getMonth() - 1, 1)
  const prevMonthDays = new Date(now.getFullYear(), now.getMonth(), 0).getDate()
  const prevEnd = new Date(now.getFullYear(), now.getMonth() - 1, Math.min(now.getDate(), prevMonthDays))
  return {
    summary: async () => (await analyticsAPI.getSummary()).data,
    bankStatus: async () => (await bankingAPI.getConnectionStatus()).data,
    planned: async () => (await analyticsAPI.getPlannedItems()).data,
    lenders: async () => loanLenders((await liabilitiesAPI.list()).data),
    spending: async () => {
      const d = (await analyticsAPI.getSpending('custom', localIso(monthStart), localIso(now))).data
      return {
        total: Number(d.total_spent),
        topCategories: (d.by_category as { category: string; total: string }[])
          .map((x) => ({ category: x.category, total: Number(x.total) }))
          .sort((a, b) => b.total - a.total)
          .slice(0, 3),
      }
    },
    prevSpending: async () =>
      Number((await analyticsAPI.getSpending('custom', localIso(prevStart), localIso(prevEnd))).data.total_spent),
    budgetLine: async () => homeBudgetLine((await budgetsAPI.list()).data.summary),
    position: async () => (await assetsAPI.netWorthPosition()).data,
    forecast: async () => {
      const f = (await analyticsAPI.getForecast('30')).data
      return {
        points: (f.timeline as { date: string; balance: string }[]).map((pt) => ({
          label: dateDayMonth(pt.date),
          value: Number(pt.balance),
        })),
        minBalance: Number(f.min_balance),
        minDate: f.min_date,
        breached: (f.breaches as string[]).length > 0,
      }
    },
    trend: async () =>
      ((await analyticsAPI.getSpendingTrend(6)).data.months as { month: string; total: string }[]).map((m) => ({
        label: monthLabel(m.month),
        value: Number(m.total),
      })),
    history: async () =>
      (await assetsAPI.netWorthHistory(12)).data.map((pt) => ({
        label: new Date(pt.date).toLocaleDateString('en-GB', { month: 'short', year: '2-digit' }),
        value: Number(pt.net_worth),
      })),
    commitments: async () => (await analyticsAPI.getCommitments()).data,
  }
}

/** The shape of text still on its way. It takes the room of the sample words,
 *  so nothing moves when the real ones land, but holds only spaces: there is
 *  no made-up figure to read, find or copy. */
function Ghost({ like }: { like: string }) {
  return (
    <span aria-hidden="true" className="rounded bg-white/[0.06] motion-safe:animate-pulse select-none">
      {like.replace(/\S/g, '\u00a0\u00a0')}
    </span>
  )
}

/** Placeholder rows, or why the rows aren't there. */
function MissingRows({ part, rows, failed }: { part: Part<unknown>; rows: number; failed: string }) {
  // Rows are 20px with 8px between: a failure keeps their height.
  if (part.status === 'error') return <div className="text-slate-400" style={{ minHeight: rows * 28 - 8 }}>{failed}</div>
  return Array.from({ length: rows }, (_, i) => (
    <div key={i} className="flex justify-between gap-3">
      {i === 0 && part.status === 'slow' ? <span className="text-slate-400">{SLOW_TEXT}</span> : <Ghost like="Payment" />}
      <Ghost like="00000" />
    </div>
  ))
}

/** A sparkline with its caption, or a box of the same height saying why not. */
function ChartSlot<T>({ part, like, failed, children }: {
  part: Part<T>
  /** Words about as long as the caption, to hold its line. */
  like: string
  failed: string
  children: (data: T) => { chart: ReactNode; caption: ReactNode } | null
}) {
  const shown = part.status === 'ready' ? children(part.data) : null
  if (part.status === 'ready' && !shown) return null
  return (
    <div className="mt-4">
      {shown?.chart ?? (
        <div
          className={`h-16 rounded-lg flex items-center justify-center text-xs text-slate-400 ${
            part.status === 'error' ? '' : 'bg-white/[0.03] motion-safe:animate-pulse'
          }`}
        >
          {part.status === 'error' ? failed : part.status === 'slow' ? SLOW_TEXT : null}
        </div>
      )}
      <div className="text-xs text-slate-500 mt-1.5">
        {shown ? shown.caption : part.status === 'error' ? '\u00a0' : <Ghost like={like} />}
      </div>
    </div>
  )
}

/** One tab, summarised: a big figure, one line of context, and a few rows.
 *  The whole card is the link — tapping anywhere goes to that tab. */
function SummaryCard({
  to, icon: Icon, title, label, explain, figure, busy, context, chart, children,
}: {
  to: string
  icon: typeof Wallet
  title: string
  label: string
  explain: string
  /** Null: not known. Never a stand-in £0. */
  figure: number | null
  /** Something on the card is still on its way. */
  busy: boolean
  context: ReactNode
  /** The tab's main chart in miniature, with a one-line caption. */
  chart?: ReactNode
  children?: ReactNode
}) {
  return (
    <Link
      to={to}
      data-reveal
      aria-busy={busy || undefined}
      className="card p-5 sm:p-6 flex flex-col group hover:border-accent/30 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
    >
      <div className="flex items-center justify-between mb-4">
        <span className="flex items-center gap-2 font-display font-semibold text-slate-100">
          <span className="w-8 h-8 rounded-xl bg-accent/15 border border-accent/20 flex items-center justify-center">
            <Icon className="w-4 h-4 text-accent" />
          </span>
          {title}
        </span>
        <ChevronRight className="w-4 h-4 text-slate-500 group-hover:text-accent transition-colors" />
      </div>
      <div className="text-xs text-slate-500 mb-1 flex items-center gap-1.5">
        {label}
        <InfoTip text={explain} side="bottom" align="left" />
      </div>
      <div className="stat-figure text-3xl sm:text-4xl text-slate-50">
        {figure !== null ? <AnimatedNumber value={figure} format={gbp} /> : busy ? <Ghost like="00000" /> : '—'}
      </div>
      <div className="text-sm mt-1.5">{context}</div>
      {chart}
      {children && <div className="mt-4 pt-4 border-t border-white/[0.06] text-sm space-y-2">{children}</div>}
    </Link>
  )
}

export default function OverviewPage() {
  const [parts, setParts] = useState(HOME_LOADING)
  const [attempt, setAttempt] = useState(0)
  const [expected] = useState(expectedSlots)
  const [connecting, setConnecting] = useState(false)
  const [message, setMessage] = useState('')

  const revealRef = useReveal(parts.summary.status === 'ready')

  useEffect(
    () => loadInOrder<HomeData>('summary', homeRequests(), (key, part) => setParts((p) => ({ ...p, [key]: part }))),
    [attempt],
  )
  const retry = useCallback(() => {
    setParts(HOME_LOADING)
    setAttempt((n) => n + 1)
  }, [])

  // Which of the two "only sometimes there" rows to keep room for next time.
  const { commitments, budgetLine } = parts
  useEffect(() => {
    if (commitments.status === 'ready') rememberSlots({ suggestions: commitments.data.some((c) => c.status === 'suggested') })
    if (budgetLine.status === 'ready') rememberSlots({ budgets: budgetLine.data !== null })
  }, [commitments, budgetLine])

  const handleConnectBank = async () => {
    setConnecting(true)
    setMessage('')
    try {
      const response = await bankingAPI.getBankConnectionURL()
      window.location.href = response.data.auth_url
    } catch (error: any) {
      setMessage(bankLinkError('Failed to get bank connection URL', error))
      setConnecting(false)
    }
  }

  return (
    <OverviewView
      parts={parts}
      expected={expected}
      message={message}
      connecting={connecting}
      onConnect={handleConnectBank}
      onRetry={retry}
      revealRef={revealRef}
    />
  )
}

function announcement(parts: HomeParts): string {
  if (parts.summary.status === 'error') return "Couldn't load your overview."
  if (parts.summary.status !== 'ready') return 'Loading your overview…'
  const all = Object.values(parts) as Part<unknown>[]
  if (all.some(isWaiting)) return 'Your overview is ready. Some of it is still loading.'
  if (all.some((p) => p.status === 'error')) return "Your overview is loaded, but some of it couldn't be loaded."
  return 'Your overview is loaded.'
}

/** Home from whatever has arrived so far. */
export function OverviewView({ parts, expected, message, connecting, onConnect, onRetry, revealRef }: {
  parts: HomeParts
  expected: Slots
  message: string
  connecting: boolean
  onConnect: () => void
  onRetry: () => void
  revealRef?: Ref<HTMLDivElement>
}) {
  return (
    <>
      <p role="status" className="sr-only">{announcement(parts)}</p>
      {parts.summary.status === 'ready' ? (
        <HomeCards
          parts={parts}
          summary={parts.summary.data}
          expected={expected}
          message={message}
          connecting={connecting}
          onConnect={onConnect}
          revealRef={revealRef}
        />
      ) : (
        <div className="max-w-7xl mx-auto px-4 py-8 text-center text-slate-500">
          <p aria-hidden="true">
            {parts.summary.status === 'error'
              ? "Couldn't load your overview."
              : parts.summary.status === 'slow'
                ? SLOW_TEXT
                : 'Loading your overview…'}
          </p>
          {parts.summary.status !== 'loading' && (
            <button className="btn-ghost mt-4 min-h-[44px]" onClick={onRetry}>Try again</button>
          )}
        </div>
      )}
    </>
  )
}

function HomeCards({ parts, summary, expected, message, connecting, onConnect, revealRef }: {
  parts: HomeParts
  summary: CashflowSummary
  expected: Slots
  message: string
  connecting: boolean
  onConnect: () => void
  revealRef?: Ref<HTMLDivElement>
}) {
  const bankStatus = dataOf(parts.bankStatus)
  const spending = dataOf(parts.spending)
  const budgetLine = dataOf(parts.budgetLine)
  const position = dataOf(parts.position)

  const hasAccounts = summary.accounts.length > 0
  const listedAccounts = summary.accounts.filter((a) => a.role !== 'excluded')
  const cashAccounts = listedAccounts.filter((a) => a.role === 'spending' || a.role === 'savings')
  const totalCash = cashAccounts.reduce((sum, a) => sum + Number(a.current_balance ?? 0), 0)
  const safeToSpend = Number(summary.safe_to_spend ?? 0)
  const suggestedCount = (dataOf(parts.commitments) ?? []).filter((c) => c.status === 'suggested').length
  const today = localIso(new Date())
  // Coming up needs both lists: with one missing it would leave out bills.
  // Lenders only name rows, so without them the bill's own label stands.
  const commitments = dataOf(parts.commitments)
  const planned = dataOf(parts.planned)
  const upcoming = commitments && planned && parts.lenders.status !== 'loading'
    ? buildUpcoming(commitments, summary.next_repayments ?? [], planned, today, 3)
    : null
  const upcomingPart = [parts.commitments, parts.planned].find((p) => p.status === 'error')
    ?? [parts.commitments, parts.planned].find((p) => p.status !== 'ready') ?? LOADING
  const lenders = dataOf(parts.lenders) ?? undefined
  // Cards plus loans, from the API's total_owed (ux T-10-13 H2); null hides the row.
  const owed = owedRow(summary)
  const investments = investmentsRow(summary)

  const prevSpending = dataOf(parts.prevSpending)
  const spendDelta = spending && prevSpending !== null ? spending.total - prevSpending : null
  const monthName = new Date().toLocaleDateString('en-GB', { month: 'long' })

  const byKey = Object.fromEntries((position?.changes ?? []).map((c) => [c.key, c]))
  const oneMonth = byKey['1m']
  const oneYear = byKey['1y']
  // The summary's own net worth stands in only once the position has failed.
  const netWorth = position ? Number(position.net_worth) : isWaiting(parts.position) ? null : Number(summary.net_worth ?? 0)
  const keepBannerRoom = hasAccounts && expected.suggestions

  return (
    <div ref={revealRef} className="max-w-7xl mx-auto px-4 py-6 sm:py-10">
      <div className="flex items-baseline justify-between mb-6 sm:mb-8">
        <h1 className="font-display font-bold text-2xl sm:text-3xl text-slate-50">Home</h1>
        {bankStatus?.last_synced_at && (
          <span className="text-xs text-slate-500 inline-flex items-center gap-1.5">
            <RefreshCw className="w-3.5 h-3.5" />
            Synced {timeAgo(bankStatus.last_synced_at)}
          </span>
        )}
      </div>

      {message && <div className="mb-6 banner-err">{message}</div>}

      {commitments === null && keepBannerRoom && (
        // Holds the banner's place, so it doesn't push the cards down later.
        <div data-slot="suggestions" className="mb-6 flex items-center gap-3 card px-4 py-3 text-sm">
          {parts.commitments.status === 'error' ? (
            <span className="text-slate-400">Couldn't check for new recurring payments</span>
          ) : (
            <span><Ghost like="10 recurring payments detected — review to keep safe-to-spend accurate" /></span>
          )}
        </div>
      )}
      {suggestedCount > 0 && (
        <Link
          to="/commitments"
          className="mb-6 flex items-center justify-between gap-3 card px-4 py-3 hover:border-accent/25 transition-colors"
        >
          <span className="flex items-center gap-2 text-sm text-slate-200">
            <Sparkles className="w-4 h-4 text-accent" />
            {suggestedCount} recurring payment{suggestedCount !== 1 ? 's' : ''} detected — review to
            keep safe-to-spend accurate
          </span>
          <ChevronRight className="w-4 h-4 text-slate-500 shrink-0" />
        </Link>
      )}

      {/* Cards left out of the forecast (owner D8, T-10-12). */}
      <RepaymentNotSetUpNotice accounts={cardsWithoutRepayment(summary.accounts)} />

      {/* First-run: nothing connected yet */}
      {!hasAccounts && (
        <div className="card-pad text-center py-14 sm:py-20 mb-8">
          <span className="inline-flex w-14 h-14 rounded-2xl bg-accent/15 border border-accent/25 items-center justify-center mb-5">
            <Plug className="w-7 h-7 text-accent" />
          </span>
          <h2 className="font-display font-semibold text-xl text-slate-100 mb-2">
            Connect your first bank
          </h2>
          <p className="text-sm text-slate-400 max-w-md mx-auto mb-6">
            Link your current accounts, savings and credit cards via open banking. Your history syncs
            automatically, and this overview fills in from there.
          </p>
          <button className="btn-primary !px-6 !py-3" onClick={onConnect} disabled={connecting}>
            {connecting ? 'Connecting…' : 'Connect bank'}
          </button>
        </div>
      )}

      {/* The three questions, one card each. Every card opens its tab. */}
      {hasAccounts && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 sm:gap-6">
          <SummaryCard
            to="/dashboard"
            icon={Wallet}
            title="Cashflow"
            label="Total cash"
            explain={EXPLAIN.totalCash}
            figure={totalCash}
            busy={[parts.forecast, parts.commitments, parts.planned].some(isWaiting)}
            context={
              <>
              <span className={safeToSpend < 0 ? 'text-neg' : 'text-slate-400'}>
                <span className={`tnum font-semibold ${safeToSpend < 0 ? 'text-neg' : 'text-slate-100'}`}>
                  {gbp(safeToSpend)}
                </span>{' '}
                safe to spend until{' '}
                {summary.next_payday ? `payday on ${dateDayMonth(summary.next_payday)}` : 'next month'}
              </span>
              {/* The card is a link already: plain text, no Review (KP19). */}
              <SafeToSpendNote total={summary.safe_to_spend_pending_keep_total} review={false} />
              </>
            }
            chart={
              <ChartSlot part={parts.forecast} like="Next 30 days lowest 00000 on" failed="Couldn't load your forecast">
                {(f) => ({
                  chart: <Sparkline data={f.points} format={gbp} zeroLine />,
                  caption: (
                    <span className={f.breached ? 'text-neg' : undefined}>
                      Next 30 days · lowest {gbp(f.minBalance)} on {dateDayMonth(f.minDate)}
                    </span>
                  ),
                })}
              </ChartSlot>
            }
          >
            {upcoming === null ? (
              <MissingRows part={upcomingPart} rows={3} failed="Couldn't load what's coming up" />
            ) : upcoming.length > 0 ? (
              upcoming.map((u) => (
                <div key={u.key} className="flex items-baseline justify-between gap-3">
                  <UpcomingLabel item={{ ...u, label: homeUpcomingLabel(u, lenders) }} linkMarker={false} />
                  <span className={`tnum shrink-0 ${upcomingAmount(u).tone}`}>
                    {upcomingAmount(u).sign}{gbp(u.amount)}
                    {upcomingShowsDate(u) && <span className="text-slate-500"> · {dateDayMonth(u.date)}</span>}
                  </span>
                </div>
              ))
            ) : (
              <div className="text-slate-500">Nothing scheduled yet — confirm your bills and income.</div>
            )}
          </SummaryCard>

          <SummaryCard
            to="/insights"
            icon={PieChart}
            title="Spending"
            label={`Money out in ${monthName}`}
            explain={EXPLAIN.moneyOut}
            figure={spending?.total ?? null}
            busy={[parts.spending, parts.prevSpending, parts.trend, parts.budgetLine].some(isWaiting)}
            context={
              parts.spending.status === 'error' ? (
                <span className="text-slate-400">Couldn't load your spending</span>
              ) : !spending || parts.prevSpending.status === 'loading' ? (
                <Ghost like="00000 less than this point last" />
              ) : spendDelta === null ? (
                <span className="text-slate-400">so far this month</span>
              ) : spendDelta === 0 ? (
                <span className="text-slate-400">same as this point last month</span>
              ) : (
                <span className={spendDelta < 0 ? 'text-pos' : 'text-warn'}>
                  {gbp(Math.abs(spendDelta))} {spendDelta < 0 ? 'less' : 'more'} than this point last month
                </span>
              )
            }
            chart={
              <ChartSlot part={parts.trend} like="Last 0 months this month highlight" failed="Couldn't load the last months">
                {(t) => t.length > 0 ? {
                  chart: <Sparkline data={t} kind="bars" format={gbp} highlightLast />,
                  caption: `Last ${t.length} months · this month highlighted`,
                } : null}
              </ChartSlot>
            }
          >
            {spending === null ? (
              <MissingRows part={parts.spending} rows={3} failed="Couldn't load your top categories" />
            ) : spending.topCategories.length > 0 ? (
              spending.topCategories.map((c) => (
                <div key={c.category} className="flex items-baseline justify-between gap-3">
                  <span className="text-slate-300 min-w-0 truncate">{c.category}</span>
                  <span className="tnum text-slate-100 shrink-0">{gbp(c.total)}</span>
                </div>
              ))
            ) : (
              <div className="text-slate-500">No spending recorded this month yet.</div>
            )}
            {expected.budgets && budgetLine === null && parts.budgetLine.status !== 'ready' && (
              <div data-slot="budgets" className="pt-3 mt-1 border-t border-white/[0.06]">
                {parts.budgetLine.status === 'error'
                  ? <span className="text-slate-400">Couldn't load your budgets</span>
                  : <Ghost like="Budgets 0 of 0 on pace" />}
              </div>
            )}
            {budgetLine && (
              // Plain text: the card is already a link into Spending (section 3).
              <div className="flex items-start gap-2 pt-3 mt-1 border-t border-white/[0.06]">
                <span className="chip-out shrink-0">Budgets</span>
                <span className="text-slate-300">
                  <b className="font-semibold text-slate-100">{budgetLine.count}</b> {budgetLine.rest}
                </span>
              </div>
            )}
          </SummaryCard>

          <SummaryCard
            to="/networth"
            icon={TrendingUp}
            title="Wealth"
            label="Net worth"
            explain={EXPLAIN.netWorth}
            figure={netWorth}
            busy={[parts.position, parts.history].some(isWaiting)}
            context={
              parts.position.status === 'error' ? (
                <span className="text-slate-400">Couldn't load how it has changed</span>
              ) : !position ? (
                <Ghost like="00000 00000 this month" />
              ) : oneMonth?.available ? (
                <span className={changeTone(Number(oneMonth.change))}>
                  <span className="tnum font-semibold">{signedGbp(Number(oneMonth.change))}</span>
                  {oneMonth.change_pct !== null && (
                    <span className="tnum"> ({signedPct(oneMonth.change_pct)})</span>
                  )}{' '}
                  <span className="text-slate-400">this month</span>
                </span>
              ) : (
                <span className="text-slate-400">tracking starts today — check back next month</span>
              )
            }
            chart={
              <ChartSlot part={parts.history} like="Past 12 months" failed="Couldn't load the past year">
                {(h) => h.length > 0 ? {
                  chart: <Sparkline data={h} color="#38BDF8" format={gbp} />,
                  caption: 'Past 12 months',
                } : null}
              </ChartSlot>
            }
          >
            {!position && isWaiting(parts.position) && <MissingRows part={parts.position} rows={2} failed="" />}
            {[{ label: 'Past year', c: oneYear }, { label: 'All time', c: byKey['all'] }]
              .filter((x) => x.c)
              .map(({ label, c }) => (
                <div key={c.key} className="flex items-baseline justify-between gap-3">
                  <span className="text-slate-300">{label}</span>
                  {c.available ? (
                    <span className={`tnum shrink-0 ${changeTone(Number(c.change))}`}>
                      {signedGbp(Number(c.change))}
                      {c.change_pct !== null && <span className="text-slate-500"> · {signedPct(c.change_pct)}</span>}
                    </span>
                  ) : (
                    <span className="text-slate-600 shrink-0">no data yet</span>
                  )}
                </div>
              ))}
            {investments && (
              <div className="flex items-baseline justify-between gap-3">
                <span className="text-slate-300">{investments.label}</span>
                <span className="tnum text-slate-200 shrink-0">{gbp(investments.amount)}</span>
              </div>
            )}
            {owed && (
              <div className="flex items-baseline justify-between gap-3">
                <span className="text-slate-300">{owed.label}</span>
                <span className="tnum text-warn shrink-0">{gbp(owed.amount)}</span>
              </div>
            )}
          </SummaryCard>
        </div>
      )}
    </div>
  )
}
