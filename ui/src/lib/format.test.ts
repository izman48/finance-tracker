import { afterEach, describe, expect, it, vi } from 'vitest'
import { metaTime } from './changes'
import { dateDMY, dateDayMonth, dateLong, money, monthLabel } from './format'

// Node's process, typed here so the test type-checks without @types/node.
declare const process: { env: Record<string, string | undefined> }

/** What each helper must print: the browser's own per-call formatting. */
const asDate = (options: Intl.DateTimeFormatOptions) => (iso: string) => new Date(iso).toLocaleDateString('en-GB', options)
const DATE_HELPERS: [string, (iso: string) => string, (iso: string) => string][] = [
  ['dateDayMonth', dateDayMonth, asDate({ day: 'numeric', month: 'short' })],
  ['dateLong', dateLong, asDate({ day: 'numeric', month: 'short', year: 'numeric' })],
  ['dateDMY', dateDMY, asDate({ day: '2-digit', month: 'short', year: 'numeric' })],
]
const NOW = new Date('2026-07-01T12:00:00Z')
const expectedMeta = (iso: string) => {
  const d = new Date(iso)
  const year = d.getFullYear() === NOW.getFullYear() ? {} : { year: 'numeric' as const }
  const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
  return `${d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...year })}, ${time}`
}

const DATES = [
  '2026-07-01', '2026-12-31', '2027-01-01', '2024-02-29', '0050-01-01', '9999-12-31',
  // Either side of the UK clock changes, and of midnight in BST.
  '2026-03-29T00:59:59Z', '2026-03-29T01:00:00Z', '2026-10-25T00:59:59Z', '2026-10-25T01:00:00Z',
  '2026-06-30T22:59:59Z', '2026-06-30T23:00:00Z', '2026-12-31T23:59:59.999Z', '2026-07-01T09:30:00',
]
const ZONES = ['Europe/London', 'UTC', 'Asia/Tokyo', 'America/Los_Angeles', 'Australia/Lord_Howe', 'Pacific/Kiritimati']

const systemZone = process.env.TZ
afterEach(() => {
  vi.restoreAllMocks()
  if (systemZone === undefined) delete process.env.TZ
  else process.env.TZ = systemZone
})

describe('shared formatters are built once, not per call', () => {
  it('formats 500 rows without building a formatter', () => {
    money(1, 'EUR')
    const builds = [
      vi.spyOn(Intl, 'NumberFormat'),
      vi.spyOn(Intl, 'DateTimeFormat'),
      // Each of these builds a formatter inside the browser when given options.
      vi.spyOn(Date.prototype, 'toLocaleDateString'),
      vi.spyOn(Date.prototype, 'toLocaleTimeString'),
    ]
    for (let i = 0; i < 500; i++) {
      for (const [, helper] of DATE_HELPERS) helper('2026-07-01')
      monthLabel('2026-07')
      metaTime('2025-10-12T14:32:00', NOW)
      money(i)
      money(i, 'EUR')
    }
    expect(builds.map((b) => b.mock.calls.length)).toEqual([0, 0, 0, 0])
  })
})

describe('dates', () => {
  // One module, zones changed under it: someone travelling with the app open.
  it.each(ZONES)('print the local day and time in %s', (zone) => {
    process.env.TZ = zone
    expect(new Intl.DateTimeFormat().resolvedOptions().timeZone).toBe(zone)
    for (const iso of DATES) {
      for (const [name, helper, expected] of DATE_HELPERS) expect(`${name} ${helper(iso)}`).toBe(`${name} ${expected(iso)}`)
      expect(metaTime(iso, NOW)).toBe(expectedMeta(iso))
    }
    expect(monthLabel('2026-07')).toBe('Jul 26')
    expect(monthLabel('2027-01')).toBe('Jan 27')
  })

  it('an unreadable date says so instead of throwing', () => {
    for (const [, helper] of DATE_HELPERS) expect(helper('not a date')).toBe('Invalid Date')
    expect(monthLabel('nope')).toBe('Invalid Date')
    expect(metaTime('not a date', NOW)).toBe('Invalid Date, Invalid Date')
  })

  it('a missing date is a dash', () => {
    for (const [, helper] of DATE_HELPERS) expect(helper('')).toBe('—')
    expect([dateDayMonth(null), dateLong(undefined), dateDMY(null)]).toEqual(['—', '—', '—'])
  })
})

describe('money', () => {
  it.each(['GBP', 'EUR', 'JPY', 'gbp'])('prints %s as a new formatter would', (currency) => {
    const fresh = new Intl.NumberFormat('en-GB', { style: 'currency', currency })
    // Amounts can arrive as strings (Decimal-as-string).
    for (const n of [0, -0, 1234.565, -1234.56, 1e21, NaN, Infinity, '12.30' as unknown as number]) {
      expect(money(n, currency)).toBe(fresh.format(n))
    }
  })

  it('a missing amount is N/A, and a malformed currency still throws, every time', () => {
    expect([money(null), money(undefined, 'EUR')]).toEqual(['N/A', 'N/A'])
    expect(() => money(1, 'POUNDS')).toThrow(RangeError)
    expect(() => money(1, 'POUNDS')).toThrow(RangeError)
  })
})
