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
  return userId ? `${KEY_PREFIX}_v2_u${userId}` : `${KEY_PREFIX}_v2`
}

function read(userId?: number | null): Cache {
  try {
    const legacyKey = userId ? `${KEY_PREFIX}_u${userId}` : KEY_PREFIX
    sessionStorage.removeItem(legacyKey)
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
    // Persist only a small offline summary, never source bodies or extractions.
    const { submission_id, candidate_id, edge_id, label, confidence, rationale, model,
      status, gated, review_case_id, student_summary, student_verdict, model_version,
      evidence_status, verified_at, limitations } = result
    const minimized: ComparisonResponse = {
      submission_id, candidate_id, edge_id, label, confidence, rationale, model,
      status, gated, review_case_id, student_summary, student_verdict, model_version,
      evidence_status, verified_at, limitations, candidate_text: null,
    }
    const keys = Object.keys(cache).sort((a, b) =>
      Date.parse(cache[a].cachedAt) - Date.parse(cache[b].cachedAt))
    while (keys.length >= MAX_CACHED_RESULTS) delete cache[keys.shift()!]
    cache[key] = {
      data: minimized,
      cachedAt: new Date().toISOString(),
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
