import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { AdminActivityResponse, AdminActivitySubmission, AdminStats } from '../../api/types'

export default function AdminDashboardPage() {
  const [stats, setStats] = useState<AdminStats | null>(null)
  const [activity, setActivity] = useState<AdminActivitySubmission[]>([])
  const [dbReady, setDbReady] = useState<'checking' | 'ok' | 'unavailable'>('checking')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [statsRes, readyRes, activityRes] = await Promise.all([
        api.get<AdminStats>('/admin/stats'),
        api.get<{ status: string }>('/health/ready'),
        api.get<AdminActivityResponse>('/admin/activity').catch(() => ({
          data: { recent_submissions: [] as AdminActivitySubmission[] },
        })),
      ])
      setStats(statsRes.data)
      setActivity(activityRes.data.recent_submissions ?? [])
      setDbReady(readyRes.data.status === 'ok' ? 'ok' : 'unavailable')
    } catch (err) {
      setError(errorMessage(err))
      setDbReady('unavailable')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <div className="stack">
      <section className="card notice-feed-header">
        <div>
          <p className="eyebrow">Operations overview</p>
          <h1>Admin dashboard</h1>
          <p className="muted">
            Live database metrics across registered accounts, official notices, source polling, and review cases.
          </p>
        </div>
        <button type="button" className="btn-secondary" disabled={loading} onClick={() => void load()}>
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </section>

      {error && <p className="error" role="alert">{error}</p>}

      {loading && !stats && (
        <section className="feed-stats" aria-label="Loading statistics" role="status">
          {[1, 2, 3, 4].map((item) => (
            <div key={item} className="feed-stat">
              <div className="skeleton" style={{ width: '55%' }} />
              <div className="skeleton" style={{ width: '35%', height: '28px', marginTop: '8px' }} />
              <div className="skeleton" style={{ width: '80%', marginTop: '8px' }} />
            </div>
          ))}
        </section>
      )}

      {stats && (
        <section className="feed-stats" aria-label="System statistics">
          <div className="feed-stat">
            <span>Registered students</span>
            <strong>{stats.total_students.toLocaleString()}</strong>
            <small>{stats.active_users.toLocaleString()} of {stats.total_users.toLocaleString()} accounts active</small>
          </div>
          <div className="feed-stat">
            <span>Current official notices</span>
            <strong>{stats.total_official_notices.toLocaleString()}</strong>
            <small>
              {stats.active_official_notices.toLocaleString()} active · {stats.flagged_official_notices.toLocaleString()} flagged
            </small>
          </div>
          <div className="feed-stat">
            <span>Student checks</span>
            <strong>{stats.total_submissions.toLocaleString()}</strong>
            <small>
              {(stats.consistent_submissions ?? 0).toLocaleString()} consistent · {(stats.suspicious_submissions ?? 0).toLocaleString()} modified/conflicting · {stats.open_review_cases.toLocaleString()} open queue
            </small>
          </div>
          <div className="feed-stat">
            <span>Official sources</span>
            <strong>{stats.active_sources.toLocaleString()}</strong>
            <small>
              {stats.poll_enabled_sources.toLocaleString()} polling · {stats.total_merkle_roots.toLocaleString()} integrity roots · DB {dbReady}
            </small>
          </div>
        </section>
      )}

      {activity.length > 0 && (
        <section className="card">
          <h2>Recent verification activity</h2>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Submission</th>
                  <th>Institution</th>
                  <th>Verdict</th>
                  <th>Status</th>
                  <th>Date</th>
                </tr>
              </thead>
              <tbody>
                {activity.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <Link to={`/result/${item.id}`}>
                        {item.title || `Submission #${item.id}`}
                      </Link>
                    </td>
                    <td>{item.institution_id ? `Institution #${item.institution_id}` : '—'}</td>
                    <td>{(item.label || 'pending').replace(/_/g, ' ')}</td>
                    <td>{item.status || '—'}</td>
                    <td>{item.created_at ? new Date(item.created_at).toLocaleString() : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section className="card">
        <h2>Portal tools</h2>
        <div className="row">
          <Link className="button-link" to="/admin/notices">Notice review & export</Link>
          <Link className="button-link" to="/admin/users">User management</Link>
          <Link className="button-link" to="/admin/sources">Institution sources</Link>
          <Link className="button-link" to="/reviewer/queue">Review queue</Link>
          <Link className="button-link" to="/admin/provenance">Integrity anchoring</Link>
        </div>
      </section>
    </div>
  )
}
