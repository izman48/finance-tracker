import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { expectedSlots, rememberSlots } from './homeSlots'

const demo = vi.hoisted(() => ({ on: false }))
vi.mock('./anonymize', () => ({ isAnonymized: () => demo.on }))

describe('homeSlots', () => {
  let store: Record<string, string>
  beforeEach(() => {
    store = {}
    demo.on = false
    vi.stubGlobal('localStorage', { getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = v } })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('remembers each flag on its own, and nothing but the two flags', () => {
    expect(expectedSlots()).toEqual({ suggestions: false, budgets: false })
    rememberSlots({ suggestions: true })
    rememberSlots({ budgets: true })
    rememberSlots({ suggestions: false })
    expect(store).toEqual({ 'home.slots': '{"suggestions":false,"budgets":true}' })
  })

  it('ignores the sample account', () => {
    demo.on = true
    rememberSlots({ budgets: true })
    expect(store).toEqual({})
  })

  it('keeps no room when storage is blocked or damaged', () => {
    store['home.slots'] = 'not json'
    expect(expectedSlots()).toEqual({ suggestions: false, budgets: false })
    vi.stubGlobal('localStorage', { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } })
    expect(expectedSlots()).toEqual({ suggestions: false, budgets: false })
    expect(() => rememberSlots({ budgets: true })).not.toThrow()
  })
})
