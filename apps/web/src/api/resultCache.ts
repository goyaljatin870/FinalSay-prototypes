import type { ComparisonResponse } from './types'

const KEY_PREFIX = 'finalsay_results'
const MAX_CACHED_RESULTS = 20
const MAX_CACHE_AGE_MS = 10 * 60 * 1000

export interface CachedResultEntry {
  data: ComparisonResponse
  cachedAt: string
}

type Cache = Record<string, CachedResultEntry>

function storageKey(userId?: number | null): string {
  return userId ? `${KEY_PREFIX}_u${userId}` : KEY_PREFIX
}

function read(userId?: number | null): Cache {
  try {
    return JSON.parse(sessionStorage.getItem(storageKey(userId)) || '{}') as Cache
  } catch {
    return {}
  }
}

export function saveResult(result: ComparisonResponse, userId?: number | null): void {
  try {
    const cache = read(userId)
    const key = String(result.submission_id)
    delete cache[key]
    // Minimize stored payload in sessionStorage (exclude bulky extracted bodies).
    const minimized: ComparisonResponse = {
      ...result,
      candidate_text: null,
      candidate_supplemental_extractions: undefined,
    }
    cache[key] = {
      data: minimized,
      cachedAt: new Date().toISOString(),
    }
    const keys = Object.keys(cache)
    if (keys.length > MAX_CACHED_RESULTS) {
      for (const oldest of keys.slice(0, keys.length - MAX_CACHED_RESULTS)) {
        delete cache[oldest]
      }
    }
    sessionStorage.setItem(storageKey(userId), JSON.stringify(cache))
  } catch {
    // Ignore storage quota or private browsing restrictions.
  }
}

export function loadResult(
  submissionId: number,
  userId?: number | null,
): CachedResultEntry | null {
  const entry = read(userId)[String(submissionId)]
  if (!entry || !entry.data || !entry.cachedAt) return null
  const age = Date.now() - Date.parse(entry.cachedAt)
  if (!Number.isFinite(age) || age < 0 || age > MAX_CACHE_AGE_MS) {
    return null
  }
  return entry
}

export function clearResultCache(): void {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const k = sessionStorage.key(i)
      if (k && k.startsWith(KEY_PREFIX)) {
        sessionStorage.removeItem(k)
      }
    }
  } catch {
    // Ignore storage restrictions.
  }
}
