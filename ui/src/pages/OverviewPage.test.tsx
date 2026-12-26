import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { OverviewView, HOME_LOADING, type HomeParts } from './OverviewPage'
import type { CashflowSummary, Commitment } from '../types'

// Synthetic figures.
const summary = {
  available_cash: 900, overdraft_cushion: 0, credit_owed: 0, total_owed: '0', net_worth: 4321, committed_before_payday: 0,
  safe_to_spend: 777, savable: 0, next_payday: '2026-10-28', next_repayments: [],
  accounts: [{ id: 'a1', display_name: 'Current', role: 'spending', current_balance: 900 }],
} as unknown as CashflowSummary
const ready = <T,>(data: T) => ({ status: 'ready' as const, data })
const failed = { status: 'error' as const }
const slow = { status: 'slow' as const }
const others = Object.keys(HOME_LOADING).filter((k) => k !== 'summary')
const all = (part: typeof failed | typeof slow) =>
  ({ ...Object.fromEntries(others.map((k) => [k, part])), summary: ready(summary) }) as unknown as HomeParts

const LOADED: HomeParts = {
  summary: ready(summary),
  bankStatus: ready({ is_connected: true, connections_count: 1, last_synced_at: null, connections: [], message: '' }),
  planned: ready([]), commitments: ready([]), lenders: ready(new Map()), budgetLine: ready(null),
  spending: ready({ total: 0, topCategories: [] }), prevSpending: ready(0),
  position: ready({ as_of: '2026-10-14', net_worth: '4321', bank: '4321', assets: '0', since: null, changes: [] }),
  forecast: ready({ points: [], minBalance: 5, minDate: '2026-10-20', breached: false }),
  trend: ready([]), history: ready([]),
}
const html = (parts: HomeParts, expected = { suggestions: false, budgets: false }) =>
  renderToStaticMarkup(
    <MemoryRouter><OverviewView parts={parts} expected={expected} message="" connecting={false} onConnect={() => {}} onRetry={() => {}} /></MemoryRouter>,
  )
const text = (h: string) => h.replace(/<[^>]+>/g, ' ').replace(/&#x27;/g, "'").replace(/\s+/g, ' ')

// What Home must never claim before it knows.
const CLAIMS = [/Nothing scheduled/, /No spending recorded/, /tracking starts today/, /Connect your first bank/, /so far this month/, /Not enough history/]

describe('Home, before the data is in', () => {
  it('claims nothing while the summary is on its way', () => {
    const t = text(html(HOME_LOADING))
    expect(t).toContain('Loading your overview')
    for (const c of [...CLAIMS, /£/]) expect(t).not.toMatch(c)
  })

  it('shows safe to spend from the summary alone, and placeholders for the rest', () => {
    const h = html({ ...HOME_LOADING, summary: ready(summary) })
    const t = text(h)
    expect(t).toMatch(/£777 safe to spend until payday on 28 Oct/)
    for (const c of CLAIMS) expect(t).not.toMatch(c)
    // One animated figure (total cash, known); spending and net worth wait.
    expect(h.match(/stat-figure/g)).toHaveLength(3)
    expect(t.match(/£0/g)).toHaveLength(1)
    expect(h).toContain('aria-busy="true"')
  })

  it('keeps room for the banner and budgets line only when they are expected', () => {
    const parts = { ...HOME_LOADING, summary: ready(summary) }
    expect(html(parts)).not.toContain('data-slot')
    const h = html(parts, { suggestions: true, budgets: true })
    expect(h.match(/data-slot/g)).toHaveLength(2)
    expect(text(h)).not.toMatch(/detected/)
  })
})

describe('Home, when a request fails or hangs', () => {
  it('never says "connect your first bank" because the summary failed', () => {
    for (const part of [failed, slow]) {
      const t = text(html({ ...LOADED, summary: part }))
      expect(t).toContain('Try again')
      for (const c of [...CLAIMS, /£/]) expect(t).not.toMatch(c)
    }
    expect(text(html({ ...LOADED, summary: failed }))).toContain("Couldn't load your overview")
  })

  it('says what could not be loaded, with no made-up figures', () => {
    const t = text(html(all(failed)))
    for (const c of CLAIMS) expect(t).not.toMatch(c)
    expect(t).toContain("Couldn't load your spending")
    expect(t).toContain("Couldn't load your forecast")
    expect(t).toContain("Couldn't load what's coming up")
    // Total cash's count-up, and the owed row, are the summary's own.
    expect(t).toMatch(/£777 safe to spend/)
  })

  it('a hung request says it is slow', () => {
    const t = text(html(all(slow)))
    for (const c of CLAIMS) expect(t).not.toMatch(c)
    expect(t).toContain('Taking longer than usual')
  })

  it('shows no partial coming-up list when the commitments failed', () => {
    const bill = { id: 'p', name: 'Laptop', direction: 'expense', kind: 'one_off', start_date: '2099-01-01', amount: 10 }
    const t = text(html({ ...LOADED, commitments: failed, planned: ready([bill as never]) }))
    expect(t).not.toContain('Laptop')
    expect(t).toContain("Couldn't load what's coming up")
  })
})

describe('Home, loaded', () => {
  it('says the true empty states', () => {
    const h = html(LOADED)
    const t = text(h)
    expect(t).toContain('Nothing scheduled yet')
    expect(t).toContain('No spending recorded this month yet')
    expect(t).toContain('same as this point last month')
    expect(h).not.toContain('aria-busy="true"')
  })

  it('offers to connect a bank only when the summary says there are no accounts', () => {
    expect(text(html({ ...HOME_LOADING, summary: ready({ ...summary, accounts: [] }) }))).toContain('Connect your first bank')
  })

  it('shows the banner for suggested commitments', () => {
    const c = { id: 'c', status: 'suggested', direction: 'expense', label: 'X', amount: 1, next_date: '2099-01-01' } as unknown as Commitment
    expect(text(html({ ...LOADED, commitments: ready([c]) }))).toContain('1 recurring payment detected')
  })

  it('announces progress in one live region that is there from the start', () => {
    const live = (p: HomeParts) => html(p).match(/role="status"[^>]*>([^<]*)</)?.[1]
    expect(live(HOME_LOADING)).toMatch(/Loading your overview/)
    expect(live({ ...HOME_LOADING, summary: ready(summary) })).toMatch(/still loading/i)
    expect(live(LOADED)).toBe('Your overview is loaded.')
    expect(live({ ...LOADED, trend: failed })).toMatch(/some of it couldn&#x27;t be loaded/)
  })
})
