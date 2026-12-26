import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { loadOrRecover } from './chunkRecovery'

const OLD = '/assets/index-old.js'
const page = (entry: string) => `<div id="root"></div><script type="module" crossorigin src="${entry}"></script>`

let store: Map<string, string>
let inputs: { type: string; value: string; getClientRects: () => unknown[] }[]
const reload = vi.fn()
const server = vi.fn()
const typed = (over = {}) => ({ type: 'text', value: 'typed', getClientRects: () => [{}], ...over })

beforeEach(() => {
  store = new Map()
  inputs = []
  reload.mockReset()
  server.mockReset().mockImplementation(async () => new Response(page('/assets/index-new.js')))
  vi.stubGlobal('fetch', server)
  vi.stubGlobal('window', { location: { reload } })
  vi.stubGlobal('document', { querySelector: () => ({ getAttribute: () => OLD }), querySelectorAll: () => inputs })
  vi.stubGlobal('sessionStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

const gone = () => Promise.reject(new Error('Failed to fetch dynamically imported module'))
const wanted = () => true

describe('loadOrRecover', () => {
  it('does nothing more when the page loads', async () => {
    expect(await loadOrRecover(async () => {}, wanted)).toBe('loaded')
    expect(server).not.toHaveBeenCalled()
  })

  it('reloads once after a deploy, then stops', async () => {
    expect(await loadOrRecover(gone, wanted)).toBe('reloading')
    expect(await loadOrRecover(gone, wanted)).toBe('updated')
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('may reload for another deploy later', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    await loadOrRecover(gone, wanted)
    vi.setSystemTime(Date.now() + 11 * 60 * 1000)
    expect(await loadOrRecover(gone, wanted)).toBe('reloading')
  })

  it('never reloads over typed text, but ignores empty and hidden fields', async () => {
    inputs = [typed()]
    expect(await loadOrRecover(gone, wanted)).toBe('updated')
    expect(reload).not.toHaveBeenCalled()
    inputs = [typed({ value: '' }), typed({ getClientRects: () => [] }), typed({ type: 'checkbox', value: 'on' })]
    expect(await loadOrRecover(gone, wanted)).toBe('reloading')
  })

  it('never reloads without an answer from the server', async () => {
    server.mockRejectedValue(new TypeError('Failed to fetch'))
    expect(await loadOrRecover(gone, wanted)).toBe('offline')
    server.mockImplementation(async () => new Response('', { status: 502 }))
    expect(await loadOrRecover(gone, wanted)).toBe('offline')
    expect(reload).not.toHaveBeenCalled()
  })

  it('never reloads when the page was left, or when it could not remember doing so', async () => {
    expect(await loadOrRecover(gone, () => false)).toBe('updated')
    vi.stubGlobal('sessionStorage', { getItem: () => { throw new Error('blocked') } })
    expect(await loadOrRecover(gone, wanted)).toBe('updated')
    expect(reload).not.toHaveBeenCalled()
  })

  it('tries again when the same build is live, without reloading', async () => {
    server.mockImplementation(async () => new Response(page(OLD)))
    const dropped = vi.fn().mockRejectedValueOnce(new Error('dropped')).mockResolvedValue(undefined)
    expect(await loadOrRecover(dropped, wanted)).toBe('loaded')
    expect(await loadOrRecover(gone, wanted)).toBe('broken')
    expect(reload).not.toHaveBeenCalled()
  })

  it('does not take another page (a proxy, a login wall) for a new build', async () => {
    server.mockImplementation(async () => new Response('<h1>Sign in to the network</h1>'))
    expect(await loadOrRecover(gone, wanted)).toBe('broken')
    expect(reload).not.toHaveBeenCalled()
  })
})
