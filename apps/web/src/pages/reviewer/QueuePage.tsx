import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { ReviewQueueItem } from '../../api/types'
import LabelBadge from '../../components/LabelBadge'

// Unresolved review queue (GET /api/reviewer/queue).
export default function QueuePage() {
  const [items, setItems] = useState<ReviewQueueItem[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    api
      .get<ReviewQueueItem[]>('/reviewer/queue')
      .then((res) => {
        if (!cancelled) setItems(res.data)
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
  }, [])

  return (
    <div className="stack">
      <div className="card">
        <h1>Review queue</h1>
        <p className="muted">Unresolved cases awaiting a reviewer decision.</p>
        {loading ? (
          <p className="muted">Loading…</p>
        ) : items.length === 0 ? (
          <p className="muted">The queue is empty. Nice work.</p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Case</th>
                  <th>Submission</th>
                  <th>Candidate</th>
                  <th>Current label</th>
                  <th>Raw score (uncalibrated)</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {items.map((it) => (
                  <tr key={it.case_id}>
                    <td>#{it.case_id}</td>
                    <td>#{it.submission.id}</td>
                    <td>{it.candidate ? `#${it.candidate.id}` : '—'}</td>
                    <td>
                      <LabelBadge label={it.label} />
                    </td>
                    <td>{it.confidence.toFixed(3)}</td>
                    <td>
                      <Link to={`/reviewer/case/${it.case_id}`}>Open</Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {error && <p className="error">{error}</p>}
      </div>
    </div>
  )
}
