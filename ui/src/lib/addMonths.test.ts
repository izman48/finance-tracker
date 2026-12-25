import { afterEach, describe, expect, it, vi } from 'vitest'
import { addMonths } from './addMonths'
import { sampleResponse } from './sampleAccount'

const isoDate = (d: Date) => d.toISOString().slice(0, 10)

describe('addMonths', () => {
  it.each([
    ['2026-12-31', 2, '2027-02-28'],
    ['2027-12-31', 2, '2028-02-29'],
    ['2027-01-31', 1, '2027-02-28'],
    ['2026-12-31', -1, '2026-11-30'],
    ['2026-12-15', 13, '2028-01-15'],
    ['2026-12-31', 0, '2026-12-31'],
  ])('%s and %i months is %s', (from, months, to) => {
    expect(isoDate(addMonths(new Date(`${from}T12:00:00Z`), months))).toBe(to)
  })

  it('leaves the date it was given alone', () => {
    const d = new Date('2026-12-31T12:00:00Z')
    addMonths(d, 2)
    expect(isoDate(d)).toBe('2026-12-31')
  })
})

describe('demo mode at the end of a month', () => {
  afterEach(() => vi.useRealTimers())

  const monthsApart = (dates: string[]) => {
    const months = dates.map((d) => Number(d.slice(0, 4)) * 12 + Number(d.slice(5, 7)))
    return new Set(months.slice(1).map((m, i) => m - months[i]))
  }

  it.each(['2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31', '2027-03-31'])(
    'on %s both projections have every month once', (today) => {
      vi.useFakeTimers({ now: new Date(`${today}T12:00:00Z`) })
      const get = (path: string, params = {}) => sampleResponse(`/api/v1${path}`, params) as any
      const wealth = get('/analytics/net-worth-projection', { target_amount: '3000000', annual_growth_pct: '5', monthly_contribution: '1000' })
      const investments = get('/holdings/projection', { months: 120 })
      expect(monthsApart(wealth.timeline.map((p: any) => p.date))).toEqual(new Set([1]))
      expect(monthsApart(investments.total.forecast.map((p: any) => p.date))).toEqual(new Set([1]))
    },
  )
})
