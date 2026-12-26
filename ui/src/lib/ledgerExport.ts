import type { Transaction } from '../types'

/** The API's largest page for the web app (EXPORT_PAGE_SIZE in banking.py). It
 *  allows 60 list requests a minute: 60,000 rows take 12. */
export const EXPORT_PAGE_SIZE = 5000

type LedgerPage = { items: Transaction[]; total: number }

/** Every row, or an error: a ledger missing rows must never be saved as if it
 *  were whole. */
export async function fetchWholeLedger(
  getPage: (page: number, pageSize: number) => Promise<LedgerPage>,
): Promise<Transaction[]> {
  const rows = new Map<string, Transaction>()
  for (let page = 1, total: number | null = null; ; page += 1) {
    const res = await getPage(page, EXPORT_PAGE_SIZE)
    total ??= res.total
    const before = rows.size
    res.items.forEach((tx) => rows.set(tx.id, tx))
    // A bank sync midway moves rows between pages.
    if (res.total !== total || rows.size !== before + res.items.length) {
      throw new Error('The ledger changed during the export')
    }
    if (rows.size >= total) return [...rows.values()]
    if (res.items.length === 0) throw new Error('The export is incomplete')
  }
}
