import axios, { type AxiosAdapter, type InternalAxiosRequestConfig } from 'axios'
import type { AxiosResponse } from 'axios'

/**
 * Answers kept for a moment, so going back to a tab doesn't ask the API again
 * for figures it gave seconds ago.
 *
 * These are money figures, so every rule here fails towards asking again:
 *  - Page memory only. Never write an answer to browser storage.
 *  - Only the reads in KEPT, and only for KEEP_MS from when they were asked.
 *    That is the longest a change made elsewhere (Claude, another device) can
 *    be missed by a page opened after it.
 *  - Everything is dropped when a write starts and again when it ends, however
 *    it ends; when the session changes; and at UK midnight. An answer lives in
 *    `kept` from the moment it is asked for, so one that was still on its way
 *    when `kept` was cleared has no place to go back to.
 *  - A page asking twice for the same thing wants it fresh ("Try again",
 *    a refresh), so only its first ask may be answered from here.
 *  - What is kept is the response text: each caller parses its own copy.
 */
export const KEEP_MS = 60_000
/** A page's repeat ask this soon is it still opening, not the user asking again. */
const OPENING_MS = 2_000
/** Don't wait on someone else's request for longer than this: it may be stuck. */
const JOIN_MS = 10_000
export const MAX_KEPT = 60
export const MAX_CHARS = 4_000_000

// A new read is asked for every time until it is added here. Never add auth,
// OAuth, audit (Changes) or sync status, nor a GET that starts something.
const KEPT = new RegExp(
  '^(' + [
    '/analytics/(summary|nudges|forecast|spending|spending/trend|commitments|planned-items)',
    '/analytics/net-worth-(history|position|decomposition|projection)',
    '/analytics/accounts/[^/]+/(repayments|statements)',
    '/assets', '/liabilities', '/card-plans', '/holdings/projection',
    '/budgets', '/budgets/history', '/plan', '/rules',
    '/banking/(accounts|transactions|transactions/facets)',
  ].join('|') + ')$',
)
const SYNC_STATUS = /^\/banking\/(status|sync-status)$/

interface Entry {
  answer: Promise<AxiosResponse>
  at: number
  done: boolean
  chars: number
  /** The page visit that last used it, and when it first did. */
  visit: number
  usedAt: number
}

const kept = new Map<string, Entry>()
/** Last sync status seen, by path: a change means a sync ran somewhere else. */
const syncSeen = new Map<string, string>()
let writes = 0
let session: unknown
let day = ''
let page: string | undefined
let visit = 0
let unsureUntil = 0

const ukDay = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/London' })

/** Forget every answer, including those still on their way. */
export function clearReads() {
  kept.clear()
  syncSeen.clear()
}

/** What is held right now (for tests). */
export const keptSize = () => ({
  answers: kept.size,
  chars: [...kept.values()].reduce((sum, e) => sum + e.chars, 0),
})

function trim(now: number) {
  let { answers, chars } = keptSize()
  for (const [key, e] of kept) { // oldest first
    const expired = now - e.at >= KEEP_MS
    if (!expired && answers <= MAX_KEPT && chars <= MAX_CHARS) continue
    kept.delete(key)
    answers -= 1
    chars -= e.chars
  }
}

const isPlain = (cfg: InternalAxiosRequestConfig) =>
  // Its own abort or timeout must stay its own.
  !cfg.signal && !cfg.cancelToken && !cfg.timeout && !cfg.responseType

export function keepReads(net: AxiosAdapter): AxiosAdapter {
  const write = async (cfg: InternalAxiosRequestConfig) => {
    writes += 1
    clearReads()
    try {
      return await net(cfg)
    } catch (e) {
      const status = axios.isAxiosError(e) ? e.response?.status : undefined
      // No answer: the API may still be saving it. Keep nothing until it must be done.
      if (!status || status >= 500) unsureUntil = Date.now() + KEEP_MS
      throw e
    } finally {
      writes -= 1
      clearReads()
    }
  }

  const syncStatus = async (cfg: InternalAxiosRequestConfig, path: string) => {
    const res = await net(cfg)
    const body = String(res.data)
    const before = syncSeen.get(path)
    if (before !== undefined && before !== body) clearReads()
    syncSeen.set(path, body)
    return res
  }

  return async (cfg) => {
    const now = Date.now()
    const here = globalThis.location?.pathname
    if (here !== page) {
      page = here
      visit += 1
    }
    // Another tab can sign out or switch account under this one.
    const today = ukDay.format(now)
    const token = cfg.headers.Authorization
    if (token !== session || today !== day) {
      clearReads()
      session = token
      day = today
    }

    const path = cfg.url ?? ''
    if ((cfg.method ?? 'get').toLowerCase() !== 'get') return write(cfg)
    if (SYNC_STATUS.test(path)) return syncStatus(cfg, path)

    const key = axios.getUri(cfg)
    if (
      !token || !KEPT.test(path) || !isPlain(cfg) || writes > 0 || now < unsureUntil
      || key.includes('include_excluded=') // the ledger export: large, and must be the ledger as it is
    ) return net(cfg)

    const hit = kept.get(key)
    if (hit) {
      const age = now - hit.at // negative if the clock was put back
      const current = age >= 0 && age < (hit.done ? KEEP_MS : JOIN_MS)
      if (current && (hit.visit !== visit || now - hit.usedAt < OPENING_MS)) {
        if (hit.visit !== visit) {
          hit.visit = visit
          hit.usedAt = now
        }
        // If the request it joined fails, it makes its own, as it would have.
        return hit.answer.then((res) => ({ ...res, headers: { ...res.headers }, config: cfg }), () => net(cfg))
      }
      kept.delete(key)
    }

    const answer = net(cfg)
    const entry: Entry = { answer, at: now, done: false, chars: 0, visit, usedAt: now }
    kept.set(key, entry)
    try {
      const res = await answer
      if (typeof res.data === 'string') {
        entry.done = true
        entry.chars = res.data.length
        trim(Date.now())
      } else if (kept.get(key) === entry) kept.delete(key)
      return { ...res, headers: { ...res.headers } }
    } catch (e) {
      if (kept.get(key) === entry) kept.delete(key)
      throw e
    }
  }
}
