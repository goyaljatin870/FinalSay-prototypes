import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { AdminStats } from '../../api/types'

export default function AdminDashboardPage() {
  const [stats, setStats] = useState<AdminStats | null>(null)
  const [dbReady, setDbReady] = useState<'checking' | 'ok' | 'unavailable'>('checking')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [statsRes, readyRes] = await Promise.all([
        api.get<AdminStats>('/admin/stats'),
        api.get<{ status: string }>('/health/ready'),
      ])
      setStats(statsRes.data)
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
            <small>{stats.open_review_cases.toLocaleString()} open reviewer queue cases</small>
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
