/**
 * Two rows on Home are only sometimes there: the "recurring payments detected"
 * banner and the budgets line. Both arrive after the cards, so without room
 * kept for them the page would jump. This browser remembers whether each was
 * there last time: two yes/no flags, no figures or names.
 */
import { isAnonymized } from './anonymize'

export interface Slots { suggestions: boolean; budgets: boolean }

const KEY = 'home.slots'

export function expectedSlots(): Slots {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}')
    return { suggestions: saved?.suggestions === true, budgets: saved?.budgets === true }
  } catch {
    return { suggestions: false, budgets: false }
  }
}

export function rememberSlots(seen: Partial<Slots>) {
  // The sample account's rows say nothing about the real one's.
  if (isAnonymized()) return
  try {
    localStorage.setItem(KEY, JSON.stringify({ ...expectedSlots(), ...seen }))
  } catch {
    // Storage blocked: Home just keeps no room.
  }
}
