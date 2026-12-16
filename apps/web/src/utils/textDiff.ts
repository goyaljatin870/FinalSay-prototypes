export interface DiffSpan {
  text: string
  type: 'same' | 'removed' | 'added'
}

export interface BoundedDiffResult {
  officialSpans: DiffSpan[]
  submittedSpans: DiffSpan[]
  truncated: boolean
  officialRemaining: string
  submittedRemaining: string
  hasChanges: boolean
}

const MAX_DP_TOKENS = 320

function tokenizePreservingWhitespace(text: string): string[] {
  return text.split(/(\s+)/).filter((t) => t.length > 0)
}

function lcsDiff(a: string[], b: string[]): { aOps: ('same' | 'removed')[]; bOps: ('same' | 'added')[] } {
  const m = a.length
  const n = b.length
  if (m === 0 && n === 0) return { aOps: [], bOps: [] }

  // Trim identical prefix & suffix to keep DP small on long notices.
  let prefix = 0
  while (prefix < m && prefix < n && a[prefix] === b[prefix]) {
    prefix++
  }
  let suffix = 0
  while (
    suffix < m - prefix &&
    suffix < n - prefix &&
    a[m - 1 - suffix] === b[n - 1 - suffix]
  ) {
    suffix++
  }

  const aMid = a.slice(prefix, m - suffix)
  const bMid = b.slice(prefix, n - suffix)
  const midM = aMid.length
  const midN = bMid.length

  const aOps: ('same' | 'removed')[] = Array(m).fill('same')
  const bOps: ('same' | 'added')[] = Array(n).fill('same')

  if (midM === 0 && midN === 0) {
    return { aOps, bOps }
  }

  // Guard against quadratic work on huge diffs: mark unmatched middle tokens directly.
  if (midM > MAX_DP_TOKENS || midN > MAX_DP_TOKENS || midM * midN > 60_000) {
    for (let i = prefix; i < m - suffix; i++) aOps[i] = 'removed'
    for (let j = prefix; j < n - suffix; j++) bOps[j] = 'added'
    return { aOps, bOps }
  }

  const dp: Uint16Array[] = Array.from({ length: midM + 1 }, () => new Uint16Array(midN + 1))
  for (let i = midM - 1; i >= 0; i--) {
    const row = dp[i]
    const nextRow = dp[i + 1]
    for (let j = midN - 1; j >= 0; j--) {
      if (aMid[i] === bMid[j]) {
        row[j] = nextRow[j + 1] + 1
      } else {
        row[j] = nextRow[j] >= row[j + 1] ? nextRow[j] : row[j + 1]
      }
    }
  }

  let i = 0
  let j = 0
  while (i < midM && j < midN) {
    if (aMid[i] === bMid[j]) {
      aOps[prefix + i] = 'same'
      bOps[prefix + j] = 'same'
      i++
      j++
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      aOps[prefix + i] = 'removed'
      i++
    } else {
      bOps[prefix + j] = 'added'
      j++
    }
  }
  while (i < midM) {
    aOps[prefix + i] = 'removed'
    i++
  }
  while (j < midN) {
    bOps[prefix + j] = 'added'
    j++
  }

  return { aOps, bOps }
}

function coalesceSpans(tokens: string[], ops: ('same' | 'removed' | 'added')[]): DiffSpan[] {
  const spans: DiffSpan[] = []
  for (let idx = 0; idx < tokens.length; idx++) {
    const token = tokens[idx]
    // Whitespace alone doesn't need diff styling unless adjacent tokens share the same op.
    const op = ops[idx]
    const last = spans[spans.length - 1]
    if (last && last.type === op) {
      last.text += token
    } else {
      spans.push({ text: token, type: op })
    }
  }
  return spans
}

/**
 * Bounded order-preserving sequence diff between official and submitted text.
 * Preserves positions, repeated tokens, punctuation, and readable spacing.
 */
export function computeBoundedSequenceDiff(
  officialText: string,
  submittedText: string,
  maxPreviewChars = 4000,
): BoundedDiffResult {
  const truncated = officialText.length > maxPreviewChars || submittedText.length > maxPreviewChars
  const officialSlice = officialText.slice(0, maxPreviewChars)
  const submittedSlice = submittedText.slice(0, maxPreviewChars)

  const aTokens = tokenizePreservingWhitespace(officialSlice)
  const bTokens = tokenizePreservingWhitespace(submittedSlice)
  const { aOps, bOps } = lcsDiff(aTokens, bTokens)

  const officialSpans = coalesceSpans(aTokens, aOps)
  const submittedSpans = coalesceSpans(bTokens, bOps)
  const hasChanges =
    aOps.some((op) => op !== 'same') ||
    bOps.some((op) => op !== 'same') ||
    officialText.slice(maxPreviewChars) !== submittedText.slice(maxPreviewChars)

  return {
    officialSpans,
    submittedSpans,
    truncated,
    officialRemaining: officialText.slice(maxPreviewChars),
    submittedRemaining: submittedText.slice(maxPreviewChars),
    hasChanges,
  }
}
