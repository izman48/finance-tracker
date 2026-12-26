import { describe, expect, it, vi } from 'vitest'
import { EXPORT_PAGE_SIZE, fetchWholeLedger } from './ledgerExport'
import type { Transaction } from '../types'

const ledger = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `t${i}` }) as Transaction)
const pager = (rows: Transaction[]) =>
  vi.fn(async (page: number, size: number) => ({
    items: rows.slice((page - 1) * size, page * size),
    total: rows.length,
  }))

describe('fetchWholeLedger', () => {
  it('reads 60,000 rows well inside the 60 requests a minute the API allows', async () => {
    const rows = ledger(60_000)
    const get = pager(rows)
    expect(await fetchWholeLedger(get)).toEqual(rows)
    expect(get).toHaveBeenCalledTimes(60_000 / EXPORT_PAGE_SIZE)
    expect(get.mock.calls.length).toBeLessThanOrEqual(20)
  })

  it('asks once for an empty or small ledger', async () => {
    for (const n of [0, 1, EXPORT_PAGE_SIZE]) {
      const get = pager(ledger(n))
      expect(await fetchWholeLedger(get)).toHaveLength(n)
      expect(get).toHaveBeenCalledTimes(1)
    }
  })

  it('fails when a request fails midway', async () => {
    const get = pager(ledger(EXPORT_PAGE_SIZE * 3))
    get.mockImplementationOnce(get.getMockImplementation()!).mockRejectedValueOnce(new Error('Network Error'))
    await expect(fetchWholeLedger(get)).rejects.toThrow('Network Error')
  })

  it('fails rather than return fewer rows than the total', async () => {
    const rows = ledger(EXPORT_PAGE_SIZE + 5)
    const short = async (page: number, size: number) => ({ items: page === 1 ? rows.slice(0, size) : [], total: rows.length })
    await expect(fetchWholeLedger(short)).rejects.toThrow(/incomplete/i)
  })

  it('fails when the ledger changes between pages', async () => {
    const rows = ledger(EXPORT_PAGE_SIZE + 5)
    const grew = async (page: number, size: number) => ({
      items: rows.slice((page - 1) * size, page * size), total: rows.length + (page - 1),
    })
    await expect(fetchWholeLedger(grew)).rejects.toThrow(/changed/i)
    // Same total, but a row slid onto the next page: one twice, one missing.
    const slid = async (page: number, size: number) => ({
      items: page === 1 ? rows.slice(0, size) : [rows[size - 1], ...rows.slice(size, -1)], total: rows.length,
    })
    await expect(fetchWholeLedger(slid)).rejects.toThrow(/changed/i)
  })
})
