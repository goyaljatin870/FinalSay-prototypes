import { beforeEach, describe, expect, it, vi } from 'vitest'
import { clearResultCache, loadResult, saveResult } from './resultCache'
import type { ComparisonResponse } from './types'

const sampleResult: ComparisonResponse = {
  submission_id: 42,
  candidate_id: 7,
  edge_id: 9,
  label: 'consistent',
  confidence: 0.95,
  rationale: 'Matched official notice.',
  model: 'mock',
  status: 'auto',
  gated: false,
  review_case_id: null,
  candidate_text: 'Large official text',
}

describe('resultCache', () => {
  beforeEach(() => {
    clearResultCache()
    vi.useRealTimers()
  })

  it('isolates cached results per user and strips bulky candidate_text', () => {
    saveResult(sampleResult, 101)
    expect(loadResult(42, 101)?.data.submission_id).toBe(42)
    expect(loadResult(42, 101)?.data.candidate_text).toBeNull()
    expect(loadResult(42, 202)).toBeNull()
  })

  it('keeps the newest entry even with descending IDs and drops snapshots', () => {
    vi.useFakeTimers()
    for (let id = 21; id > 0; id--) {
      vi.advanceTimersByTime(10)
      saveResult({ ...sampleResult, submission_id: id, historical_official_text: 'private body' }, 101)
    }
    expect(loadResult(21, 101)).toBeNull()
    expect(loadResult(1, 101)?.data.submission_id).toBe(1)
    expect(loadResult(1, 101)?.data.historical_official_text).toBeUndefined()
  })

  it('expires cached entries past max age and clears on logout', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-16T00:00:00Z'))
    saveResult(sampleResult, 101)
    expect(loadResult(42, 101)).not.toBeNull()

    vi.advanceTimersByTime(11 * 60 * 1000)
    expect(loadResult(42, 101)).toBeNull()

    saveResult(sampleResult, 101)
    clearResultCache()
    expect(loadResult(42, 101)).toBeNull()
  })
})
