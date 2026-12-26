/** Shared money/date formatting. One definition each — don't re-declare per file. */

const GBP = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' })
const GBP0 = new Intl.NumberFormat('en-GB', {
  style: 'currency',
  currency: 'GBP',
  maximumFractionDigits: 0,
})

// Building an Intl formatter costs far more than using one, and so does
// toLocaleDateString with options (it builds one inside): keep one of each.
const byCurrency = new Map([['GBP', GBP]])
function currencyFormat(currency: string) {
  let format = byCurrency.get(currency)
  if (!format) {
    format = new Intl.NumberFormat('en-GB', { style: 'currency', currency })
    byCurrency.set(currency, format)
  }
  return format
}

/** toLocaleDateString('en-GB', options) with one kept formatter. A kept
 *  formatter is stuck in the time zone it was built in, so this one prints UTC
 *  and is handed the local clock: it follows a device that changes zone. */
export function localDateFormat(options: Intl.DateTimeFormatOptions) {
  const format = new Intl.DateTimeFormat('en-GB', { ...options, timeZone: 'UTC' })
  return (date: Date) => {
    const local = new Date(0)
    local.setUTCFullYear(date.getFullYear(), date.getMonth(), date.getDate())
    local.setUTCHours(date.getHours(), date.getMinutes())
    // format() throws on an invalid date; toLocaleDateString says this.
    return Number.isNaN(local.getTime()) ? 'Invalid Date' : format.format(local)
  }
}

export const dayMonth = localDateFormat({ day: 'numeric', month: 'short' })
export const dayMonthYear = localDateFormat({ day: 'numeric', month: 'short', year: 'numeric' })
const paddedDayMonthYear = localDateFormat({ day: '2-digit', month: 'short', year: 'numeric' })
const monthYear = localDateFormat({ month: 'short', year: '2-digit' })

/** £1,234.56 — pennies included (lists, exact figures). */
export const gbp = (n: number) => GBP.format(n)

/** £1,235 — whole pounds (headlines, chart axes). */
export const gbp0 = (n: number) => GBP0.format(n)

/** "+£1,240" / "−£380" — signed, whole pounds, never "+£-380". */
export const signedGbp = (n: number) => `${n < 0 ? '−' : '+'}${GBP0.format(Math.abs(n))}`

/** "+3.2%" / "−1.0%" from a decimal-as-string percent; null passes through. */
export function signedPct(pct: string | null) {
  if (pct === null) return null
  const n = Number(pct)
  return `${n < 0 ? '−' : '+'}${Math.abs(n).toFixed(1)}%`
}

/** Colour class for a signed change: up mint, down rose, flat neutral. */
export const changeTone = (change: number) =>
  change > 0 ? 'text-pos' : change < 0 ? 'text-neg' : 'text-slate-300'

/** Any-currency, null-tolerant variant for optional balances. */
export function money(amount: number | null | undefined, currency = 'GBP') {
  if (amount === null || amount === undefined) return 'N/A'
  return currencyFormat(currency).format(amount)
}

/** "1 Jul" */
export function dateDayMonth(date: string | null | undefined) {
  if (!date) return '—'
  return dayMonth(new Date(date))
}

/** "1 Jul 2026" */
export function dateLong(date: string | null | undefined) {
  if (!date) return '—'
  return dayMonthYear(new Date(date))
}

/** "01 Jul 2026" — 2-digit day (transaction tables). */
export function dateDMY(date: string | null | undefined) {
  if (!date) return '—'
  return paddedDayMonthYear(new Date(date))
}

/** "Jul 26" from a "YYYY-MM" key. */
export function monthLabel(ym: string) {
  const [y, m] = ym.split('-').map(Number)
  return monthYear(new Date(y, m - 1, 1))
}

/** "just now" / "5m ago" / "3h ago" / "2d ago" */
export function timeAgo(iso: string | null) {
  if (!iso) return null
  const mins = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hours = Math.floor(mins / 60)
  if (hours < 48) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}
