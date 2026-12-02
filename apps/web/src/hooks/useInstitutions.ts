import { useEffect, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { InstitutionChoice } from '../api/types'

const CACHE_TTL_MS = 30_000
const INVALIDATE_EVENT = 'finalsay-institutions-invalidated'

let cachedInstitutions: InstitutionChoice[] | null = null
let cachedAt = 0
let inflightRequest: Promise<InstitutionChoice[]> | null = null

function hasFreshCache(): boolean {
  return cachedInstitutions !== null && Date.now() - cachedAt < CACHE_TTL_MS
}

async function fetchInstitutionsShared(): Promise<InstitutionChoice[]> {
  if (hasFreshCache() && cachedInstitutions !== null) {
    return cachedInstitutions
  }
  if (!inflightRequest) {
    inflightRequest = api
      .get<InstitutionChoice[]>('/institutions')
      .then((res) => {
        cachedInstitutions = res.data
        cachedAt = Date.now()
        return res.data
      })
      .finally(() => {
        inflightRequest = null
      })
  }
  return inflightRequest
}

/** Clears cached college metadata and prompts mounted consumers to reload. */
export function invalidateInstitutions(): void {
  cachedInstitutions = null
  cachedAt = 0
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(INVALIDATE_EVENT))
  }
}

/** Shares the active college list across views using a deduplicated TTL cache. */
export function useInstitutions(enabled = true) {
  const [institutions, setInstitutions] = useState<InstitutionChoice[]>(() =>
    enabled && hasFreshCache() && cachedInstitutions ? cachedInstitutions : [],
  )
  const [loading, setLoading] = useState<boolean>(() =>
    enabled ? !(hasFreshCache() && cachedInstitutions !== null) : false,
  )
  const [error, setError] = useState('')
  const [version, setVersion] = useState(0)

  useEffect(() => {
    const onInvalidate = () => setVersion((v) => v + 1)
    window.addEventListener(INVALIDATE_EVENT, onInvalidate)
    return () => window.removeEventListener(INVALIDATE_EVENT, onInvalidate)
  }, [])

  useEffect(() => {
    if (!enabled) {
      setInstitutions([])
      setLoading(false)
      setError('')
      return
    }
    let cancelled = false
    setError('')
    if (hasFreshCache() && cachedInstitutions !== null) {
      setInstitutions(cachedInstitutions)
      setLoading(false)
      return () => {
        cancelled = true
      }
    }
    setLoading(true)
    fetchInstitutionsShared()
      .then((data) => {
        if (!cancelled) setInstitutions(data)
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [enabled, version])

  return { institutions, loading, error }
}
