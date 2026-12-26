import { useEffect } from 'react'
import type { LoadFailure } from '../lib/chunkRecovery'

let lastShown = -Infinity

/** Holds the page's place while its code or the session loads. The spinner
 *  waits a moment, so a quick load shows nothing; one loading state straight
 *  after another keeps it on screen. `.page-loading` also hides the footer,
 *  which would otherwise jump down when the page arrives. */
export function PageLoading() {
  const carriesOn = performance.now() - lastShown < 100
  useEffect(
    () => () => {
      lastShown = performance.now()
    },
    [],
  )
  return (
    <div className="page-loading" role="status">
      <span className="sr-only">Loading…</span>
      <div className={`flex items-center justify-center min-h-[50vh] ${carriesOn ? '' : 'animate-appear-late'}`} aria-hidden="true">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600" />
      </div>
    </div>
  )
}

const MESSAGE: Record<LoadFailure, string> = {
  offline: "This page couldn't load. Check your connection and try again.",
  updated: 'nilu. has been updated. Reload to open this page. Anything typed but not saved will be lost.',
  broken: "This page couldn't load. Reloading may fix it.",
}

export function PageLoadFailed({ failure, onRetry }: { failure: LoadFailure; onRetry: () => void }) {
  const offline = failure === 'offline'
  useEffect(() => {
    if (!offline) return
    window.addEventListener('online', onRetry)
    return () => window.removeEventListener('online', onRetry)
  }, [offline, onRetry])
  return (
    <div className="min-h-[70vh] flex items-center justify-center px-4">
      <div className="max-w-md w-full card p-8 text-center" role="alert">
        <p className="text-slate-300">{MESSAGE[failure]}</p>
        <button type="button" onClick={offline ? onRetry : () => window.location.reload()} className="btn-primary mt-6">
          {offline ? 'Try again' : 'Reload'}
        </button>
      </div>
    </div>
  )
}
