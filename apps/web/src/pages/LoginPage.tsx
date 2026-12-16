import { useEffect, useState } from 'react'
import { useLocation, useNavigate, Link, Navigate } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { api, errorMessage, warmBackend } from '../api/client'

export default function LoginPage() {
  const { user, loading, sessionNotice, clearSessionNotice, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [resetEnabled, setResetEnabled] = useState(true)

  useEffect(() => {
    warmBackend()
    let active = true
    api
      .get<{ email_delivery_configured: boolean }>('/auth/capabilities')
      .then((res) => {
        if (active) setResetEnabled(Boolean(res.data?.email_delivery_configured))
      })
      .catch(() => {
        // Keep default if capabilities probe fails during cold start.
      })
    return () => {
      active = false
    }
  }, [])

  const rawFrom = (location.state as { from?: string } | null)?.from || '/'
  const from =
    rawFrom.startsWith('/') && !rawFrom.startsWith('//') && !rawFrom.startsWith('/login')
      ? rawFrom
      : '/'

  if (!loading && user) {
    return <Navigate to={from} replace />
  }

  const doLogin = async (e: string, p: string) => {
    if (busy) return
    setError('')
    clearSessionNotice()
    setBusy(true)
    try {
      await login(e.trim(), p)
      navigate(from, { replace: true })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="narrow">
      <div className="card">
        <h1>Log in</h1>
        {sessionNotice && <p className="banner" role="status">{sessionNotice}</p>}
        <form
          onSubmit={(ev) => {
            ev.preventDefault()
            void doLogin(email, password)
          }}
        >
          <label>
            Email
            <input
              type="email"
              value={email}
              onChange={(ev) => setEmail(ev.target.value)}
              required
            />
          </label>
          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(ev) => setPassword(ev.target.value)}
              required
            />
          </label>
          {error && <p className="error">{error}</p>}
          <button type="submit" disabled={busy}>
            {busy ? 'Signing in…' : 'Log in'}
          </button>
        </form>
        <p className="muted">
          No account? <Link to="/register">Register</Link>
          {resetEnabled && (
            <>
              {' '}· <Link to="/forgot-password">Forgot password?</Link>
            </>
          )}
        </p>
        {(import.meta.env.DEV || import.meta.env.VITE_ENABLE_DEMO_LOGIN === 'true') && (
          <div style={{ marginTop: '1.25rem', paddingTop: '1rem', borderTop: '1px solid #e5e0d8', fontSize: '0.875rem' }}>
            <p style={{ margin: '0 0 0.5rem', fontWeight: 600 }}>Demo credentials (click to fill):</p>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn-secondary"
                disabled={busy}
                style={{ fontSize: '0.8rem', padding: '0.35rem 0.65rem' }}
                onClick={() => {
                  setEmail('student@finalsay.local')
                  setPassword('Student123!')
                }}
              >
                Student (student@finalsay.local)
              </button>
              <button
                type="button"
                className="btn-secondary"
                disabled={busy}
                style={{ fontSize: '0.8rem', padding: '0.35rem 0.65rem' }}
                onClick={() => {
                  setEmail('admin@finalsay.local')
                  setPassword('AdminPass12345678!')
                }}
              >
                Admin (admin@finalsay.local)
              </button>
            </div>
          </div>
        )}
      </div>

    </div>
  )
}
