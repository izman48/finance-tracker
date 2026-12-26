/** What to do when a page's code won't download.
 *
 *  Pages are separate files with a content hash in their names. A deploy
 *  replaces them, so a tab left open asks for a file that is gone. Reloading
 *  gets the new version, but only when there is one: a reload with no
 *  connection swaps the app for the browser's error page. */

/** Why a page can't be shown: no answer from the server, a newer version that
 *  needs a reload we won't do unasked, or something a reload won't fix. */
export type LoadFailure = 'offline' | 'updated' | 'broken'

const RELOADED_AT = 'pageLoad.reloadedAt'
const RELOAD_GAP_MS = 10 * 60 * 1000
const CHECK_TIMEOUT_MS = 10_000

/** Is the server now serving a different build from this tab's? null: no answer. */
async function newerBuildLive(): Promise<boolean | null> {
  const mine = document.querySelector('script[type="module"][src]')?.getAttribute('src')
  const giveUp = new AbortController()
  const timer = setTimeout(() => giveUp.abort(), CHECK_TIMEOUT_MS)
  try {
    const res = await fetch('/', { cache: 'no-store', signal: giveUp.signal })
    if (!res.ok) return null
    const html = await res.text()
    // Something that isn't this app (a proxy's page) is no reason to reload.
    return !!mine && html.includes('id="root"') && !html.includes(`"${mine}"`)
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

/** Text the user can see that a reload would throw away. */
function hasTypedInput(): boolean {
  return [...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input, textarea')].some(
    (el) => !['checkbox', 'radio', 'hidden'].includes(el.type) && el.value !== '' && el.getClientRects().length > 0,
  )
}

/** One automatic reload per tab every ten minutes, so it can never loop. */
function claimReload(): boolean {
  try {
    const last = Number(sessionStorage.getItem(RELOADED_AT) ?? 0)
    if (Date.now() - last < RELOAD_GAP_MS) return false
    sessionStorage.setItem(RELOADED_AT, String(Date.now()))
    return true
  } catch {
    return false // can't remember having reloaded, so don't
  }
}

/** Load a page, recovering once if it fails. `wanted` turns false when the
 *  user has gone elsewhere; from then on nothing may reload under them. */
export async function loadOrRecover(
  load: () => Promise<unknown>,
  wanted: () => boolean,
): Promise<'loaded' | 'reloading' | LoadFailure> {
  try {
    await load()
    return 'loaded'
  } catch {
    const newer = await newerBuildLive()
    if (newer === null) return 'offline'
    if (newer) {
      if (!wanted() || hasTypedInput() || !claimReload()) return 'updated'
      window.location.reload()
      return 'reloading'
    }
    // Same build and the server answers: the connection dropped. Once more.
    try {
      await load()
      return 'loaded'
    } catch {
      return 'broken'
    }
  }
}
