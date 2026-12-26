import { ComponentType, useEffect, useState } from 'react'
import { PageLoadFailed, PageLoading } from '../components/PageLoading'
import { loadOrRecover, LoadFailure } from './chunkRecovery'
import { restoreScroll } from './reloadScroll'

export interface LazyPage {
  (): JSX.Element
  /** Download the page's code ahead of time. Rejects if that fails. */
  preload: () => Promise<void>
}

/** A page whose code is downloaded when first needed.
 *
 *  Not React.lazy: that shows its fallback even for code already downloaded,
 *  and React then keeps a fallback up for half a second, so every first tab
 *  switch would be slower. This renders at once when the code is here. */
export function lazyPage(load: () => Promise<{ default: ComponentType }>): LazyPage {
  let loaded: ComponentType | null = null
  let pending: Promise<void> | null = null

  const preload = () =>
    (pending ??= load().then(
      (module) => {
        loaded = module.default
      },
      (error) => {
        pending = null // let the next attempt ask again
        throw error
      },
    ))

  function Page() {
    const [Loaded, setLoaded] = useState<ComponentType | null>(() => loaded)
    const [failure, setFailure] = useState<LoadFailure | null>(null)
    const [attempt, setAttempt] = useState(0)

    useEffect(() => {
      if (Loaded) return restoreScroll()
      let left = false
      void loadOrRecover(preload, () => !left).then((result) => {
        if (left || result === 'reloading') return
        if (result === 'loaded') setLoaded(() => loaded)
        else setFailure(result)
      })
      return () => {
        left = true
      }
    }, [Loaded, attempt])

    if (Loaded) return <Loaded />
    if (failure) {
      return (
        <PageLoadFailed
          failure={failure}
          onRetry={() => {
            setFailure(null)
            setAttempt((n) => n + 1)
          }}
        />
      )
    }
    return <PageLoading />
  }
  Page.preload = preload
  return Page
}
