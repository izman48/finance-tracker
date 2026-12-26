import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import axios, { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

// The real client (services/api.ts) over a fake network that counts requests.
// Each answer carries a serial number, so a test can tell a kept one from a new one.
const store = new Map<string, string>()
const place = { pathname: '/home' }
type Reply = { status?: number; body?: string; wait?: Promise<unknown>; dropped?: boolean }
let calls: string[] = []
let serial = 0
let test = 0
let reply: (cfg: InternalAxiosRequestConfig) => Reply = () => ({})

let api: typeof import('./api')
let cache: typeof import('./readCache')
let anonymize: typeof import('../lib/anonymize')

beforeAll(async () => {
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  })
  vi.stubGlobal('location', place)
  vi.stubGlobal('window', { location: { reload: () => {} }, dispatchEvent: () => true })
  axios.defaults.adapter = async (cfg) => {
    calls.push(`${cfg.method} ${axios.getUri(cfg).split('/api/v1')[1]}`)
    const body = JSON.stringify({ n: ++serial, list: [{ total: '1.00' }] })
    const r = reply(cfg)
    await r.wait
    if (r.dropped) throw new AxiosError('Network Error', 'ERR_NETWORK', cfg)
    const res: AxiosResponse = { data: r.body ?? body, status: r.status ?? 200, statusText: '', headers: {}, config: cfg }
    if (res.status >= 400) throw new AxiosError('failed', undefined, cfg, null, res)
    return res
  }
  api = await import('./api')
  cache = await import('./readCache')
  anonymize = await import('../lib/anonymize')
})

beforeEach(() => {
  // A day apart, so nothing carries over from one test to the next.
  vi.useFakeTimers({ now: Date.UTC(2026, 5, 1 + test++, 12) })
  store.set('token', 'user-a')
  cache.clearReads()
  calls = []
  reply = () => ({})
  goTo('/start')
})
afterEach(() => vi.useRealTimers())

const goTo = (path: string) => { place.pathname = path }
const summary = async () => (await api.analyticsAPI.getSummary()).data
const later = (ms: number) => vi.setSystemTime(Date.now() + ms)
const sent = () => vi.advanceTimersByTimeAsync(0)
const hold = () => {
  let go = () => {}
  const wait = new Promise<void>((r) => { go = r })
  return { wait, go }
}
/** Load on one page, then ask again from another. */
const revisit = async (between: () => unknown = () => {}) => {
  goTo('/home')
  const first = await summary()
  await between()
  goTo('/dashboard')
  const second = await summary()
  return second.n === first.n ? 'kept' : 'asked again'
}

describe('going back to a tab', () => {
  it('asks the API once', async () => {
    expect(await revisit()).toBe('kept')
    expect(calls).toEqual(['get /analytics/summary'])
  })
  it('asks again after a minute, counted from when the answer was asked for', async () => {
    const slow = hold()
    reply = () => ({ wait: slow.wait })
    goTo('/home')
    const first = summary()
    await sent()
    later(5_000)
    slow.go()
    const { n } = await first
    later(54_999)
    goTo('/dashboard')
    expect((await summary()).n).toBe(n)
    later(1)
    goTo('/home')
    expect((await summary()).n).not.toBe(n)
  })
  it('asks again after UK midnight, which is 23:00 UTC in summer', async () => {
    vi.setSystemTime(Date.UTC(2027, 6, 20, 22, 59, 50))
    expect(await revisit(() => later(15_000))).toBe('asked again')
  })
  it('asks again if the clock was put back', async () => {
    expect(await revisit(() => later(-60_000))).toBe('asked again')
  })
  it('keeps different questions apart', async () => {
    const n = async (q: Promise<{ data: any }>) => (await q).data.n
    const list = (category: string[]) => n(api.bankingAPI.getTransactions({ category }))
    const answers = [
      await n(api.analyticsAPI.getForecast('30')), await n(api.analyticsAPI.getForecast('90')),
      await list(['a']), await list(['a', 'b']), await list(['b']),
    ]
    expect(new Set(answers).size).toBe(5)
  })
  it('gives each page its own copy', async () => {
    goTo('/home')
    const first = await summary()
    first.list[0].total = 'changed'
    first.list.push('more')
    goTo('/dashboard')
    expect((await summary()).list).toEqual([{ total: '1.00' }])
    expect(calls.length).toBe(1)
  })
})

describe('asking again on the same page always reaches the API', () => {
  it('a refresh', async () => {
    goTo('/home'); await summary()
    goTo('/dashboard'); await summary()
    later(2_500); await summary()
    later(2_500); await summary()
    expect(calls.length).toBe(3)
  })
  it('Try again after a failure, at once', async () => {
    reply = () => ({ status: 500 })
    await expect(summary()).rejects.toThrow()
    reply = () => ({})
    await summary()
    expect(calls.length).toBe(2)
  })
  it('Try again while the first request is stuck, whose late answer never replaces the newer one', async () => {
    const stuck = hold()
    reply = () => ({ wait: stuck.wait })
    const first = summary()
    await sent()
    later(5_000)
    reply = () => ({})
    const second = await summary()
    stuck.go()
    expect((await first).n).not.toBe(second.n)
    goTo('/x')
    expect((await summary()).n).toBe(second.n)
  })
  it('but one page asking twice while it opens sends one request', async () => {
    await summary(); later(300); await summary()
    expect(calls.length).toBe(1)
  })
})

describe('whatever could change the figures clears them', () => {
  it('a write', async () => {
    expect(await revisit(() => api.analyticsAPI.skipCommitment('c'))).toBe('asked again')
  })
  it('a refused write', async () => {
    expect(await revisit(async () => {
      reply = () => ({ status: 409 })
      await api.analyticsAPI.skipCommitment('c').catch(() => {})
      reply = () => ({})
    })).toBe('asked again')
  })
  it('nothing is kept or reused while a bank sync is running, nor from before it ended', async () => {
    const slow = hold()
    reply = (cfg) => (cfg.method === 'post' ? { wait: slow.wait } : {})
    const sync = api.bankingAPI.syncTransactions()
    await sent()
    expect(await revisit()).toBe('asked again')
    const during = (await summary()).n
    slow.go()
    await sync
    goTo('/insights')
    expect((await summary()).n).not.toBe(during)
    expect(await revisit()).toBe('kept')
  })
  it.each([
    ['no answer', { dropped: true }], ['a 502', { status: 502 }],
  ])('a write that ended with %s may still land: nothing is kept for a minute', async (_, bad) => {
    reply = () => bad
    await api.analyticsAPI.skipCommitment('c').catch(() => {})
    reply = () => ({})
    expect(await revisit(() => later(5_000))).toBe('asked again')
    later(56_000)
    expect(await revisit()).toBe('kept')
  })
  it('a sync seen to have run elsewhere', async () => {
    let at = '1'
    reply = (cfg) => (cfg.url === '/banking/status' ? { body: `{"last_synced_at":"${at}"}` } : {})
    await api.bankingAPI.getConnectionStatus()
    expect(await revisit(() => api.bankingAPI.getConnectionStatus())).toBe('kept')
    at = '2'
    expect(await revisit(() => { later(3_000); return api.bankingAPI.getConnectionStatus() })).toBe('asked again')
  })
  it('a 401', async () => {
    expect(await revisit(async () => {
      reply = () => ({ status: 401 })
      await api.assetsAPI.list().catch(() => {})
      expect(cache.keptSize().answers).toBe(0)
      reply = () => ({})
      store.set('token', 'user-a')
    })).toBe('asked again')
  })
  it('logging in', async () => {
    expect(await revisit(() => api.authApi.login('a@example.com', 'x'))).toBe('asked again')
  })
  it('another account, even when another tab switched it', async () => {
    expect(await revisit(() => store.set('token', 'user-b'))).toBe('asked again')
  })
  it('entering and leaving demo mode, whose sample figures are never kept', async () => {
    goTo('/home'); await summary()
    anonymize.setAnonymized(true)
    expect(cache.keptSize().answers).toBe(0)
    goTo('/dashboard')
    expect((await summary()).n).toBeUndefined()
    expect(cache.keptSize().answers).toBe(0)
    anonymize.setAnonymized(false)
    goTo('/home')
    expect((await summary()).n).toBeDefined()
    expect(calls.length).toBe(2)
  })
})

describe('a read that began before', () => {
  const across = async (event: () => unknown) => {
    const slow = hold()
    reply = (cfg) => (cfg.url === '/analytics/summary' ? { wait: slow.wait } : {})
    goTo('/home')
    const old = summary()
    await sent()
    await event()
    reply = () => ({})
    goTo('/dashboard')
    const after = await summary() // must not join the old one
    slow.go()
    expect((await old).n).not.toBe(after.n)
    goTo('/insights')
    expect((await summary()).n).toBe(after.n)
  }
  it('a write never fills the cache after it', () => across(() => api.analyticsAPI.skipCommitment('c')))
  it('an account switch never fills the cache after it', () => across(() => store.set('token', 'user-c')))
  it('a logout never fills the cache after it', async () => {
    const slow = hold()
    reply = () => ({ wait: slow.wait })
    const old = summary()
    await sent()
    store.delete('token'); cache.clearReads() // what logout() in useAuth does
    slow.go()
    await old
    expect(cache.keptSize().answers).toBe(0)
  })
})

describe('requests on their way', () => {
  it('are shared between pages', async () => {
    const slow = hold()
    reply = () => ({ wait: slow.wait })
    goTo('/home'); const a = summary()
    await sent()
    goTo('/dashboard'); const b = summary()
    await sent()
    slow.go()
    expect((await a).n).toBe((await b).n)
    expect(await a).not.toBe(await b)
    expect(calls.length).toBe(1)
  })
  it('are not waited on once they look stuck', async () => {
    reply = () => ({ wait: new Promise(() => {}) })
    goTo('/home'); void summary()
    await sent()
    later(10_000)
    reply = () => ({})
    goTo('/dashboard')
    await summary()
    expect(calls.length).toBe(2)
  })
  it('a shared failure sends the second caller to the API itself', async () => {
    const slow = hold()
    reply = () => ({ wait: slow.wait, dropped: true })
    goTo('/home'); const a = summary().catch(() => 'failed')
    await sent()
    goTo('/dashboard'); const b = summary()
    await sent()
    reply = () => ({})
    slow.go()
    expect(await a).toBe('failed')
    expect((await b).n).toBeDefined()
  })
  it('one that can be aborted is never shared', async () => {
    const stop = new AbortController()
    const slow = hold()
    reply = () => ({ wait: slow.wait })
    goTo('/home')
    const a = api.default.get('/analytics/summary', { signal: stop.signal }).catch(() => 'aborted')
    await sent()
    goTo('/dashboard'); const b = summary()
    await sent()
    stop.abort()
    slow.go()
    expect(await a).toBe('aborted')
    expect((await b).n).toBeDefined()
    expect(calls.length).toBe(2)
  })
})

describe('never kept', () => {
  it.each<[string, () => Promise<unknown>]>([
    ['who is signed in', () => api.authApi.me()],
    ['Changes', () => api.auditAPI.list()],
    ['OAuth consent', () => api.oauthApi.details({})],
    ['bank status', () => api.bankingAPI.getConnectionStatus()],
    ['sync status', () => api.syncStatusAPI.get()],
    ['Connect', () => api.bankingAPI.getBankConnectionURL()],
    ['Reconnect', () => api.bankingAPI.getReconnectURL('c')],
    ['a shared rule pack', () => api.rulesAPI.previewShared('code')],
    ['the ledger export', () => api.bankingAPI.getTransactions({ include_excluded: true, page: 1 })],
  ])('%s', async (_, ask) => {
    goTo('/a'); await ask()
    goTo('/b'); await ask()
    expect(calls.length).toBe(2)
    expect(cache.keptSize().answers).toBe(0)
  })
})

it('a long session stays small', async () => {
  for (let i = 0; i < 500; i++) await api.bankingAPI.getTransactions({ search: `s${i}` })
  expect(cache.keptSize().answers).toBe(cache.MAX_KEPT)
  reply = () => ({ body: JSON.stringify('x'.repeat(1_500_000)) })
  for (let i = 0; i < 5; i++) await api.bankingAPI.getTransactions({ search: `big${i}` })
  expect(cache.keptSize().chars).toBeLessThanOrEqual(cache.MAX_CHARS)
  expect(cache.keptSize().answers).toBe(2)
  later(61_000)
  reply = () => ({})
  await summary()
  expect(cache.keptSize().answers).toBe(1)
})
