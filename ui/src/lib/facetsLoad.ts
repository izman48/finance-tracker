import { withTimeout } from './forecastLoad'

/**
 * Loads Spending's category and merchant lists when a picker first opens, and
 * again after an edit the next time one is open. Kept free of React so the
 * rules are unit-tested; `useFacets` wires it to the page.
 */
export interface Facets {
  categories: string[]
  merchants: string[]
}

export interface FacetsView {
  /** null until the first load lands. A refresh keeps the last lists up. */
  facets: Facets | null
  failed: boolean
}

/** Long: a big account's lists over a slow connection must still arrive. */
export const FACETS_TIMEOUT_MS = 60_000

export function facetsLoader(fetchFacets: () => Promise<Facets>, onChange: (view: FacetsView) => void) {
  let facets: Facets | null = null
  let loaded: number | null = null
  let pending: number | null = null
  /** Fetch the lists for this version of the data, unless they are here or on the way. */
  return (version: number) => {
    if (version === loaded || version === pending) return
    pending = version
    onChange({ facets, failed: false })
    withTimeout(fetchFacets(), FACETS_TIMEOUT_MS).then(
      (next) => {
        if (pending !== version) return // a newer load took over
        pending = null
        loaded = version
        facets = next
        onChange({ facets, failed: false })
      },
      () => {
        if (pending !== version) return
        pending = null
        onChange({ facets, failed: true })
      },
    )
  }
}
