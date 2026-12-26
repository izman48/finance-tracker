/** Keeps your place when you reload. The browser does this by itself only if
 *  the page is on screen by the time it finishes loading; a page whose code
 *  arrives after that would start at the top. */

const KEY = 'reload.scroll'

/** Call once at startup. */
export function rememberScroll() {
  window.addEventListener('pagehide', () => {
    try {
      sessionStorage.setItem(KEY, JSON.stringify([window.location.pathname, window.scrollY]))
    } catch {
      // private mode: a reload starts at the top
    }
  })
}

let pending = true

/** Call when a page is first shown; only the first call after a reload moves. */
export function restoreScroll() {
  if (!pending) return
  pending = false
  const [navigation] = performance.getEntriesByType('navigation') as PerformanceNavigationTiming[]
  if (!navigation || navigation.type === 'navigate') return
  try {
    const [path, y] = JSON.parse(sessionStorage.getItem(KEY) ?? '[]')
    if (path === window.location.pathname && y > 0) window.scrollTo(0, y)
  } catch {
    // nothing remembered
  }
}
