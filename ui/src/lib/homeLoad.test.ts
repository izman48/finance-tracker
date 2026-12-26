import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HEAD_START_MS, loadInOrder, SLOW_MS, type Part } from './homeLoad'

type Data = { summary: string; cheap: string; heavy: string }

function setup() {
  const sent: string[] = []
  const settle: Record<string, { ok: (v: string) => void; fail: () => void }> = {}
  const request = (key: string) => () => {
    sent.push(key)
    return new Promise<string>((resolve, reject) => {
      settle[key] = { ok: resolve, fail: () => reject(new Error('dropped')) }
    })
  }
  const parts: Record<string, Part<string>[]> = { summary: [], cheap: [], heavy: [] }
  const stop = loadInOrder<Data>(
    'summary',
    { heavy: request('heavy'), summary: request('summary'), cheap: request('cheap') },
    (key, part) => { parts[key].push(part) },
  )
  return { sent, settle, parts, stop }
}
const flush = () => vi.advanceTimersByTimeAsync(0)

describe('loadInOrder', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('asks for the first part alone, then the rest as soon as it answers', async () => {
    const t = setup()
    expect(t.sent).toEqual(['summary'])
    t.settle.summary.ok('s')
    await flush()
    expect(t.sent).toEqual(['summary', 'heavy', 'cheap'])
  })

  it('reports each part when it arrives, without waiting for the slow one', async () => {
    const t = setup()
    t.settle.summary.ok('s')
    await flush()
    expect(t.parts.summary).toEqual([{ status: 'ready', data: 's' }])
    t.settle.cheap.ok('c')
    await flush()
    expect(t.parts.cheap).toEqual([{ status: 'ready', data: 'c' }])
    expect(t.parts.heavy).toEqual([])
  })

  it('still asks for the rest, once, when the first part fails or hangs', async () => {
    const failed = setup()
    failed.settle.summary.fail()
    await flush()
    expect(failed.parts.summary).toEqual([{ status: 'error' }])
    expect(failed.sent).toHaveLength(3)

    const hung = setup()
    await vi.advanceTimersByTimeAsync(HEAD_START_MS)
    expect(hung.sent).toHaveLength(3)
    hung.settle.summary.ok('late')
    await flush()
    expect(hung.sent).toHaveLength(3)
  })

  it('says a hung part is slow, and still takes a late answer', async () => {
    const t = setup()
    t.settle.summary.ok('s')
    await flush()
    await vi.advanceTimersByTimeAsync(SLOW_MS)
    expect(t.parts.heavy).toEqual([{ status: 'slow' }])
    t.settle.heavy.ok('h')
    await flush()
    expect(t.parts.heavy).toEqual([{ status: 'slow' }, { status: 'ready', data: 'h' }])
    expect(t.parts.summary).toEqual([{ status: 'ready', data: 's' }])
  })

  it('reports nothing and asks for nothing more once stopped', async () => {
    const t = setup()
    t.stop()
    t.settle.summary.ok('s')
    await vi.advanceTimersByTimeAsync(SLOW_MS * 2)
    expect(t.sent).toEqual(['summary'])
    expect(t.parts).toEqual({ summary: [], cheap: [], heavy: [] })
  })
})
