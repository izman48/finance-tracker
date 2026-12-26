/**
 * How Home loads. The summary (safe to spend) is cheap and the other requests
 * are not, and they all compete for the same API workers: so it is asked for
 * alone, the rest go out right after it, and each part of the page fills when
 * its own answer arrives. Free of React and the DOM so the rules are tested.
 */

/** The longest the first request holds the others back. This is time alone on
 *  the server, which is all it needs (the summary takes tens of ms there): on a
 *  slow network the rest need not also wait for its answer to travel back. */
export const HEAD_START_MS = 300
/** After this a waiting part says so. A late answer still replaces it. */
export const SLOW_MS = 10_000

export type Part<T> = { status: 'loading' | 'slow' | 'error' } | { status: 'ready'; data: T }

export const LOADING: Part<never> = { status: 'loading' }

export const dataOf = <T>(part: Part<T>): T | null => (part.status === 'ready' ? part.data : null)

/** Still waiting for an answer, however long it has been. */
export const isWaiting = (part: Part<unknown>) => part.status === 'loading' || part.status === 'slow'

/** Returns a function that stops the load (unmount or retry). */
export function loadInOrder<T extends object>(
  first: keyof T,
  requests: { [K in keyof T]: () => Promise<T[K]> },
  report: <K extends keyof T>(key: K, part: Part<T[K]>) => void,
): () => void {
  let stopped = false
  let restSent = false
  const timers: ReturnType<typeof setTimeout>[] = []

  const send = async <K extends keyof T>(key: K) => {
    const slow = setTimeout(() => { if (!stopped) report(key, { status: 'slow' }) }, SLOW_MS)
    timers.push(slow)
    let part: Part<T[K]>
    try {
      part = { status: 'ready', data: await requests[key]() }
    } catch {
      part = { status: 'error' }
    }
    clearTimeout(slow)
    if (!stopped) report(key, part)
  }
  const sendRest = () => {
    if (stopped || restSent) return
    restSent = true
    for (const key of Object.keys(requests) as (keyof T)[]) if (key !== first) void send(key)
  }

  void send(first).then(sendRest)
  timers.push(setTimeout(sendRest, HEAD_START_MS))
  return () => {
    stopped = true
    timers.forEach(clearTimeout)
  }
}
