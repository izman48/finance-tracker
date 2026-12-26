import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { OverviewPage, pageAt, SIGNED_IN_PAGES } from '../lib/pages'
import type { LazyPage } from '../lib/lazyPage'
import { useAuth } from './useAuth'

const SETTLE_MS = 1500

const idle = () =>
  new Promise<void>((resolve) => {
    // Safari has no requestIdleCallback.
    if ('requestIdleCallback' in window) window.requestIdleCallback(() => resolve(), { timeout: 2000 })
    else setTimeout(resolve, 200)
  })

/** Download the pages likely to be opened next, so opening them doesn't wait
 *  for the network: Home while someone signs in, every other page once they
 *  have. One at a time, after the page on screen has its own code. A failure
 *  ends it quietly; only a page someone opens may show an error or reload. */
export function usePrefetchPages() {
  const { isAuthenticated } = useAuth()
  const { pathname } = useLocation()
  const signingIn = pathname === '/login' || pathname === '/register'

  useEffect(() => {
    const next: LazyPage[] = isAuthenticated ? SIGNED_IN_PAGES : signingIn ? [OverviewPage] : []
    const saveData = (navigator as { connection?: { saveData?: boolean } }).connection?.saveData
    if (next.length === 0 || saveData) return
    let stopped = false
    const run = async () => {
      await pageAt(window.location.pathname, isAuthenticated)?.preload()
      // Signed in, the page on screen is now loading its figures: they go first.
      if (isAuthenticated) await new Promise((resolve) => setTimeout(resolve, SETTLE_MS))
      for (const page of next) {
        await idle()
        if (stopped) return
        await page.preload()
      }
    }
    run().catch(() => {})
    return () => {
      stopped = true
    }
  }, [isAuthenticated, signingIn])
}
