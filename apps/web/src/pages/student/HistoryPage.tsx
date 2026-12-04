import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { StudentSubmissionHistoryItem, StudentSubmissionHistoryPage } from '../../api/types'
import LabelBadge from '../../components/LabelBadge'

export default function HistoryPage() {
  const [items, setItems] = useState<StudentSubmissionHistoryItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const pageSize = 20

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await api.get<StudentSubmissionHistoryPage>('/notices/student/history', {
        params: { page, page_size: pageSize },
      })
      setItems(res.data.items)
      setTotal(res.data.total)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }, [page])

  useEffect(() => {
    void load()
  }, [load])

  const pageCount = Math.max(1, Math.ceil(total / pageSize))

  return (
    <div className="stack">
      <section className="card notice-feed-header">
        <div>
          <p className="eyebrow">Your verification record</p>
          <h1>Verification history</h1>
          <p className="muted">
            Submissions you sent to FinalSay for official notice comparison.
          </p>
        </div>
        <Link className="button-link" to="/submit">Check a new notice</Link>
      </section>

      <section className="card">
        {error && <p className="error" role="alert">{error}</p>}
        {loading ? (
          <p className="muted" role="status">Loading verification history…</p>
        ) : items.length === 0 ? (
          <div className="feed-empty">
            <strong>No notice checks yet.</strong>
            <p>Submit a forwarded notice or document to see its comparison result here.</p>
            <Link className="button-link" to="/submit">Submit your first notice</Link>
          </div>
        ) : (
          <>
            <p className="muted">{total.toLocaleString()} submissions · page {page} of {pageCount}</p>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Submission</th>
                    <th>Institution</th>
                    <th>Result</th>
                    <th>Matched notice</th>
                    <th>Checked</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.submission_id}>
                      <td>
                        <strong>{item.title || `Submission #${item.submission_id}`}</strong>
                        {item.preview && <div className="muted">{item.preview}</div>}
                      </td>
                      <td>{item.institution_name ?? '—'}</td>
                      <td>
                        <LabelBadge label={item.label} />
                        <div className="muted">{item.edge_status}</div>
                      </td>
                      <td>{item.candidate_title || (item.candidate_id ? `Notice #${item.candidate_id}` : 'No match found')}</td>
                      <td>{new Date(item.created_at).toLocaleString()}</td>
                      <td>
                        <Link to={`/result/${item.submission_id}`}>Open result</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pageCount > 1 && (
              <div className="row" style={{ marginTop: '1rem' }}>
                <button type="button" className="btn-secondary" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                  Previous
                </button>
                <button type="button" className="btn-secondary" disabled={page >= pageCount} onClick={() => setPage((p) => p + 1)}>
                  Next
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  )
}
