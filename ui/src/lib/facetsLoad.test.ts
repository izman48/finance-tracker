import { afterEach, describe, expect, it, vi } from 'vitest'
import { FACETS_TIMEOUT_MS, facetsLoader, type Facets, type FacetsView } from './facetsLoad'

const lists = (name: string): Facets => ({ categories: [name], merchants: [name] })
const settle = () => new Promise((r) => setTimeout(r, 0))

function setup() {
  const calls: { resolve: (f: Facets) => void; reject: (e: Error) => void }[] = []
  const views: FacetsView[] = []
  const load = facetsLoader(
    () => new Promise<Facets>((resolve, reject) => calls.push({ resolve, reject })),
    (v) => views.push(v),
  )
  return { calls, views, load, last: () => views[views.length - 1] }
}

afterEach(() => vi.useRealTimers())

describe('facetsLoader', () => {
  it('asks once however often pickers open', async () => {
    const t = setup()
    t.load(0)
    t.load(0)
    expect(t.calls).toHaveLength(1)
    expect(t.last()).toEqual({ facets: null, failed: false })
    t.calls[0].resolve(lists('a'))
    await settle()
    t.load(0)
    expect(t.calls).toHaveLength(1)
    expect(t.last()).toEqual({ facets: lists('a'), failed: false })
  })

  it('refreshes after an edit, keeping the old lists up meanwhile', async () => {
    const t = setup()
    t.load(0)
    t.calls[0].resolve(lists('a'))
    await settle()
    t.load(1)
    expect(t.last()).toEqual({ facets: lists('a'), failed: false })
    t.calls[1].resolve(lists('b'))
    await settle()
    expect(t.last().facets).toEqual(lists('b'))
  })

  it('can be tried again after a dropped connection', async () => {
    const t = setup()
    t.load(0)
    t.calls[0].reject(new Error('Network Error'))
    await settle()
    expect(t.last()).toEqual({ facets: null, failed: true })
    t.load(0)
    expect(t.last()).toEqual({ facets: null, failed: false })
    t.calls[1].resolve(lists('a'))
    await settle()
    expect(t.last()).toEqual({ facets: lists('a'), failed: false })
  })

  it('ignores an answer from before the edit', async () => {
    const t = setup()
    t.load(0)
    t.load(1)
    t.calls[1].resolve(lists('new'))
    t.calls[0].resolve(lists('old'))
    await settle()
    expect(t.last().facets).toEqual(lists('new'))
  })

  it('a request that never answers ends as a failure', async () => {
    vi.useFakeTimers()
    const t = setup()
    t.load(0)
    await vi.advanceTimersByTimeAsync(FACETS_TIMEOUT_MS)
    expect(t.last().failed).toBe(true)
  })
})
