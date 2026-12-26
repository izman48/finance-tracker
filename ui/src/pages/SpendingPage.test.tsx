import { act } from 'react-dom/test-utils'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Typing, ticking a row or opening one must not redraw the charts or the other
// rows: on a slow phone that made every keystroke lag.
const n = vi.hoisted(() => ({ donut: 0, months: 0, rows: 0, sheet: '' }))
const api = vi.hoisted(() => ({ getTransactions: vi.fn(), getSpending: vi.fn(), selectMonth: null as unknown as (month: string) => void }))

vi.mock('../services/api', () => ({
  analyticsAPI: { getSpending: api.getSpending, getSummary: async () => ({ data: { accounts: [] } }) },
  bankingAPI: {
    getTransactions: api.getTransactions,
    getAccounts: async () => ({ data: [{ id: 'a1', display_name: 'Current' }] }),
    getTransactionFacets: async () => ({ data: { categories: ['Food'], merchants: ['Shop'] } }),
  },
}))
vi.mock('recharts', () => {
  const Box = ({ children }: any) => <div>{children}</div>
  const None = () => null
  return { ResponsiveContainer: Box, PieChart: () => { n.donut++; return null }, Pie: None, Cell: None, Tooltip: None }
})
vi.mock('../components/MonthlySpendingChart', () => ({
  default: ({ onSelectMonth }: any) => { n.months++; api.selectMonth = onSelectMonth; return null },
}))
// Drawn once by each mobile card and once by each desktop row.
vi.mock('../components/SpendingPaidBack', () => ({
  PaidBackChip: () => { n.rows++; return null }, PaidBackLine: () => null, CategoryPaidBack: () => null,
}))
vi.mock('../components/TransactionDetailSheet', () => ({
  default: ({ transaction }: any) => { n.sheet = transaction.id; return null },
}))
vi.mock('../components/AddRuleModal', () => ({ default: () => null }))
vi.mock('../components/PayOnFinanceModal', () => ({ default: () => null }))
vi.mock('../components/budgets/BudgetsPanel', () => ({ default: () => null }))
vi.mock('../components/ui/AnimatedNumber', () => ({ default: () => null }))
vi.mock('../components/ui/InfoTip', () => ({ default: () => null }))
vi.mock('../components/ui/Toast', () => ({ useToast: () => () => {} }))
vi.mock('../components/ui/useReveal', () => ({ default: () => ({ current: null }) }))

import SpendingPage from './SpendingPage'

// Just enough DOM for React to render into; the suite has no browser DOM.
// Handlers are called through the props React keeps on each node.
class El {
  nodeType = 1
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  childNodes: any[] = []
  parentNode: any = null
  style = { setProperty() {} }
  options: any[] = []
  value = ''
  text = ''
  attrs: Record<string, string> = {}
  ownerDocument: any
  nodeName: string
  tagName: string
  constructor(name: string) { this.nodeName = this.tagName = name.toUpperCase(); this.ownerDocument = doc }
  get firstChild() { return this.childNodes[0] ?? null }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null }
  get textContent(): string { return this.text + this.childNodes.map((c) => c.textContent).join('') }
  set textContent(v: string) { this.childNodes = []; this.text = v }
  setAttribute(k: string, v: string) { this.attrs[k] = v }
  removeAttribute(k: string) { delete this.attrs[k] }
  hasAttribute(k: string) { return k in this.attrs }
  getAttribute(k: string) { return this.attrs[k] ?? null }
  addEventListener() {}
  removeEventListener() {}
  scrollIntoView() {}
  removeChild(c: any) { this.childNodes = this.childNodes.filter((x) => x !== c); c.parentNode = null; return c }
  insertBefore(c: any, before: any) {
    c.parentNode?.removeChild(c)
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, c)
    c.parentNode = this
    return c
  }
  appendChild(c: any) { return this.insertBefore(c, null) }
}
const doc: any = {
  nodeType: 9, activeElement: null, addEventListener() {}, removeEventListener() {},
  createElement: (t: string) => new El(t),
  createElementNS: (_: string, t: string) => new El(t),
  createTextNode: (t: string) => ({ nodeType: 3, nodeValue: t, parentNode: null, get textContent() { return this.nodeValue } }),
}

let root: Root
let page: El
const props = (e: any) => e[Object.keys(e).find((k) => k.startsWith('__reactProps$'))!]
const all = (match: (e: any) => boolean, from: any = page): any[] =>
  [...(from.nodeType === 1 && match(from) ? [from] : []), ...(from.childNodes ?? []).flatMap((c: any) => all(match, c))]
const button = (text: string) => all((e) => e.tagName === 'BUTTON' && e.textContent === text)[0]
const searchInput = () => all((e) => e.tagName === 'INPUT' && props(e).placeholder?.startsWith('Search'))[0]
const boxes = () => all((e) => e.tagName === 'INPUT' && props(e).className?.startsWith('checkbox'))
const type = (text: string) => props(searchInput()).onChange({ target: { value: text } })
const click = (e: any) => act(async () => props(e).onClick({ stopPropagation() {} }))
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const lastQuery = () => api.getTransactions.mock.calls[api.getTransactions.mock.calls.length - 1][0]
const reset = () => { Object.assign(n, { donut: 0, months: 0, rows: 0 }); api.getTransactions.mockClear() }
const drawn = () => ({ donut: n.donut, months: n.months, rows: n.rows })
const NOTHING = { donut: 0, months: 0, rows: 0 }

const ROWS = 50
async function open(stored: Record<string, string> = {}) {
  const store = new Map(Object.entries(stored))
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v) })
  root = createRoot(page as any)
  await act(async () => root.render(<SpendingPage />))
  await wait(1000)
  expect(n.rows).toBeGreaterThanOrEqual(ROWS * 2)
  expect(n.donut).toBeGreaterThan(0)
  reset()
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('document', doc)
  vi.stubGlobal('window', {
    document: doc, location: { search: '' }, HTMLIFrameElement: class {}, addEventListener() {}, removeEventListener() {}, scrollTo() {},
    setTimeout: (f: () => void, ms: number) => setTimeout(f, ms), clearTimeout: (t: any) => clearTimeout(t),
  })
  page = new El('div')
  api.getSpending.mockImplementation(async () => ({
    data: {
      period_start: '2026-01-01', period_end: '2026-01-31', total_spent: 10, charged_to_credit: 0, paid_from_cash: 10,
      composition: null, by_category: [{ category: 'Food', total: 10, count: 1 }], top_merchants: [],
    },
  }))
  api.getTransactions.mockImplementation(async () => ({
    data: {
      total: ROWS,
      items: Array.from({ length: ROWS }, (_, i) => ({
        id: `t${i}`, account_id: 'a1', transaction_type: 'debit', amount: i, currency: 'GBP', description: `Shop ${i}`,
        merchant_name: null, category: 'Food', transaction_date: '2026-01-02', excluded_reason: null,
      })),
    },
  }))
})
afterEach(async () => {
  await act(async () => root.unmount())
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('SpendingPage redraws only what changed', () => {
  it('a keystroke redraws no row and no chart, and searches once typing stops', async () => {
    await open()
    for (const t of ['t', 'te', 'tes']) {
      await act(async () => type(t))
      expect(props(searchInput()).value).toBe(t)
      await wait(100)
    }
    expect(drawn()).toEqual(NOTHING)
    expect(api.getTransactions).not.toHaveBeenCalled()
    await wait(300)
    expect(api.getTransactions).toHaveBeenCalledTimes(1)
    expect(lastQuery().search).toBe('tes')
    expect({ donut: n.donut, months: n.months }).toEqual({ donut: 0, months: 0 })
  })

  it('ticking a row redraws that row only (its card and its table row), and ticks add up', async () => {
    await open()
    await act(async () => props(boxes()[3]).onChange())
    expect(drawn()).toEqual({ ...NOTHING, rows: 2 })
    await act(async () => props(boxes()[7]).onChange())
    expect(page.textContent).toContain('2 transactions selected')
    await act(async () => props(boxes()[3]).onChange())
    expect(page.textContent).toContain('1 transaction selected')
    expect(boxes().map((b, i) => (props(b).checked ? i : -1)).filter((i) => i >= 0)).toEqual([7, ROWS + 7])
  })

  it('opening a transaction redraws no row and no chart', async () => {
    await open()
    await click(all((e) => e.tagName === 'TR' && e.textContent.includes('Shop 9'))[0])
    expect(n.sheet).toBe('t9')
    expect(drawn()).toEqual(NOTHING)
  })

  it('a second tap on the chosen month clears it (no stale handler)', async () => {
    await open()
    await act(async () => api.selectMonth('2026-02'))
    await wait(0)
    expect(api.getSpending.mock.calls.some((c) => c[0] === 'custom' && c[1] === '2026-02-01' && c[2] === '2026-02-28')).toBe(true)
    api.getSpending.mockClear()
    await act(async () => api.selectMonth('2026-02'))
    await wait(0)
    expect(api.getSpending.mock.calls[0][0]).toBe('since_payday')
  })
})

describe('SpendingPage search box', () => {
  it('Clear all drops text that has not been searched yet', async () => {
    await open({ 'insights.excludeCommitments': '1' })
    await act(async () => type('tesco'))
    await click(button('Clear all'))
    expect(props(searchInput()).value).toBe('')
    await wait(1000)
    expect(api.getTransactions.mock.calls.map((c) => c[0].search)).not.toContain('tesco')
    expect(lastQuery().search).toBeUndefined()
  })

  it("the search chip's X clears the box, waiting text included", async () => {
    await open()
    await act(async () => type('tes'))
    await wait(300)
    await act(async () => type('tesco'))
    await click(button('“tes”'))
    expect(props(searchInput()).value).toBe('')
    await wait(1000)
    expect(lastQuery().search).toBeUndefined()
    expect(button('“tesco”')).toBeUndefined()
  })

  it('switching section straight after typing still applies the text, and the box shows it on return', async () => {
    await open()
    await act(async () => type('tesco'))
    await click(button('Overview'))
    await wait(1000)
    expect(lastQuery().search).toBe('tesco')
    await click(button('Activity'))
    expect(props(searchInput()).value).toBe('tesco')
  })

  it('a letter typed just as the search goes out is kept', async () => {
    await open()
    await act(async () => type('tes'))
    await act(async () => {
      vi.advanceTimersByTime(300)
      type('tesc')
    })
    expect(props(searchInput()).value).toBe('tesc')
    await wait(300)
    expect(lastQuery().search).toBe('tesc')
  })
})
