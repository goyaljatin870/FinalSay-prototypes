import { describe, expect, it } from 'vitest'
import { computeBoundedSequenceDiff } from './textDiff'

describe('computeBoundedSequenceDiff', () => {
  it('detects swapped values ("Exam 10 Fee 20" vs "Exam 20 Fee 10")', () => {
    const res = computeBoundedSequenceDiff('Exam 10 Fee 20', 'Exam 20 Fee 10')
    expect(res.hasChanges).toBe(true)
    expect(res.officialSpans.some((s) => s.type === 'removed')).toBe(true)
    expect(res.submittedSpans.some((s) => s.type === 'added')).toBe(true)
  })

  it('detects repeated tokens ("Exam 10" vs "Exam 10 10")', () => {
    const res = computeBoundedSequenceDiff('Exam 10', 'Exam 10 10')
    expect(res.hasChanges).toBe(true)
    expect(res.submittedSpans.some((s) => s.type === 'added' && s.text.includes('10'))).toBe(true)
  })

  it('handles identical inputs, dates, negation, and Unicode cleanly', () => {
    const same = computeBoundedSequenceDiff('सूचना 15 March 2026', 'सूचना 15 March 2026')
    expect(same.hasChanges).toBe(false)

    const neg = computeBoundedSequenceDiff(
      'Registration is open for Semester IV.',
      'Registration is not open for Semester IV.',
    )
    expect(neg.hasChanges).toBe(true)
    expect(neg.submittedSpans.some((s) => s.type === 'added' && s.text.includes('not'))).toBe(true)
  })

  it('detects a change past the 4,000-char preview boundary and reports truncation', () => {
    const prefix = 'A '.repeat(2100)
    const res = computeBoundedSequenceDiff(`${prefix}15 March 2026`, `${prefix}18 March 2026`, 4000)
    expect(res.truncated).toBe(true)
    expect(res.hasChanges).toBe(true)
    expect(res.officialRemaining).toContain('15 March 2026')
    expect(res.submittedRemaining).toContain('18 March 2026')
  })
})
