/** `d` moved by whole months, as a new date. A day the month doesn't have
 *  becomes its last one (31 Dec + 2 months = 28 Feb), the same rule as the
 *  API's `_add_months`. `setMonth` alone rolls over into March instead. */
export function addMonths(d: Date, months: number): Date {
  const out = new Date(d)
  out.setUTCDate(1)
  out.setUTCMonth(out.getUTCMonth() + months)
  const lastDay = new Date(Date.UTC(out.getUTCFullYear(), out.getUTCMonth() + 1, 0)).getUTCDate()
  out.setUTCDate(Math.min(d.getUTCDate(), lastDay))
  return out
}
