import type { ComparisonResponse } from './types'

// The classification outcome is only returned by POST /ingest/submit; there is
// no GET endpoint that re-derives the relationship label for a submission. We
// cache the outcome in sessionStorage so the /result/:id page can show the
// label + confidence + rationale after navigation (and across a reload within
// the session).
const KEY = 'finalsay_results'

type Cache = Record<string, ComparisonResponse>

const MAX_CACHED_RESULTS = 20

function read(): Cache {
  try {
    return JSON.parse(sessionStorage.getItem(KEY) || '{}') as Cache
  } catch {
    return {}
  }
}

export function saveResult(result: ComparisonResponse): void {
  try {
    const cache = read()
    const key = String(result.submission_id)
    delete cache[key]
    cache[key] = result
    const keys = Object.keys(cache)
    if (keys.length > MAX_CACHED_RESULTS) {
      for (const oldest of keys.slice(0, keys.length - MAX_CACHED_RESULTS)) {
        delete cache[oldest]
      }
    }
    sessionStorage.setItem(KEY, JSON.stringify(cache))
  } catch {
    // Ignore storage quota or private browsing restrictions.
  }
}

export function loadResult(submissionId: number): ComparisonResponse | null {
  return read()[String(submissionId)] ?? null
}

export function clearResultCache(): void {
  try {
    sessionStorage.removeItem(KEY)
  } catch {
    // Ignore storage restrictions.
  }
}
