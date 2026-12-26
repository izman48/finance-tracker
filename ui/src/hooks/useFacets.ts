import { useEffect, useRef, useState } from 'react'
import { bankingAPI } from '../services/api'
import { facetsLoader, type FacetsView } from '../lib/facetsLoad'

/** The category and merchant lists, loaded only while a picker that uses them
 *  is open. `version` changes after an edit; a failed load retries on the
 *  next open or with `retry`. */
export function useFacets(open: boolean, version: number) {
  const [view, setView] = useState<FacetsView>({ facets: null, failed: false })
  const loader = useRef<ReturnType<typeof facetsLoader> | null>(null)
  loader.current ??= facetsLoader(() => bankingAPI.getTransactionFacets().then((res) => res.data), setView)
  const load = loader.current
  useEffect(() => {
    if (open) load(version)
  }, [open, version, load])
  return { ...view, retry: () => load(version) }
}
