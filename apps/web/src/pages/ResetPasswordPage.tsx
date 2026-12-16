import { useEffect, useState, type FormEvent } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { api, errorMessage, warmBackend } from '../api/client'

export default function ResetPasswordPage() {
  const location = useLocation()
  const [searchParams] = useSearchParams()
  const initialToken = searchParams.get('token') ?? ''
  const isResetView = location.pathname === '/reset-password' || Boolean(initialToken)
  const [email, setEmail] = useState('')
  const [token, setToken] = useState(initialToken)
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [requestMsg, setRequestMsg] = useState('')
  const [resetMsg, setResetMsg] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<'request' | 'reset' | null>(null)
  const [capabilityState, setCapabilityState] = useState<'loading' | 'available' | 'unavailable' | 'failed'>('loading')

  const loadCapabilities = async (isActive?: () => boolean) => {
    setCapabilityState('loading')
    try {
      const res = await api.get<{ email_delivery_configured?: unknown }>('/auth/capabilities')
      if (isActive && !isActive()) return
      if (res.data?.email_delivery_configured === true) {
        setCapabilityState('available')
      } else if (res.data?.email_delivery_configured === false) {
        setCapabilityState('unavailable')
      } else {
        setCapabilityState('failed')
      }
    } catch {
      if (isActive && !isActive()) return
      setCapabilityState('failed')
    }
  }

  useEffect(() => {
    warmBackend()
    let active = true
    void loadCapabilities(() => active)
    return () => {
      active = false
    }
  }, [])

  const requestReset = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy || capabilityState !== 'available') return
    const trimmed = email.trim()
    if (!trimmed) {
      setError('Enter your registered email address.')
      return
    }
    setError('')
    setRequestMsg('')
    setBusy('request')
    try {
      const res = await api.post<{ message: string }>('/auth/forgot-password', { email: trimmed })
      setRequestMsg(res.data.message)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const submitReset = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    if (!token.trim()) {
      setError('Enter the password reset token.')
      return
    }
    if (newPassword.length < 8 || !/[A-Za-z]/.test(newPassword) || !/[0-9]/.test(newPassword)) {
      setError('New password must be at least 8 characters and include letters and numbers.')
      return
    }
    if (newPassword !== confirmPassword) {
      setError('New passwords do not match.')
      return
    }
    setError('')
    setResetMsg('')
    setBusy('reset')
    try {
      const res = await api.post<{ message: string }>('/auth/reset-password', {
        token: token.trim(),
        new_password: newPassword,
      })
      setResetMsg(res.data.message)
      setToken('')
      setNewPassword('')
      setConfirmPassword('')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="narrow stack">
      {!isResetView ? (
        <section className="card">
          <h1>Reset password</h1>
          <p className="muted">
            Enter your registered email to receive a single-use password reset link.
          </p>
          <form onSubmit={(ev) => void requestReset(ev)}>
            <label>
              Registered email
              <input
                type="email"
                value={email}
                onChange={(ev) => setEmail(ev.target.value)}
                autoComplete="email"
                required
              />
            </label>
            <button type="submit" disabled={busy !== null || capabilityState !== 'available'}>
              {busy === 'request'
                ? 'Requesting…'
                : capabilityState === 'loading'
                  ? 'Checking mail availability…'
                  : 'Request reset'}
            </button>
          </form>
          {capabilityState === 'loading' && (
            <p className="muted" role="status">
              Checking whether password reset email delivery is available…
            </p>
          )}
          {capabilityState === 'unavailable' && (
            <p className="banner banner-warn" role="status">
              Password reset email delivery is not configured on this server. Contact an administrator to reset your password.
            </p>
          )}
          {capabilityState === 'failed' && (
            <div className="banner banner-bad" role="alert">
              Could not confirm whether password reset email delivery is available.{' '}
              <button type="button" className="btn-secondary" onClick={() => void loadCapabilities()}>
                Retry check
              </button>
            </div>
          )}
          {requestMsg && <p className="banner banner-ok" role="status">{requestMsg}</p>}
          {error && <p className="error" role="alert">{error}</p>}
          <p className="muted">
            Already have a reset token? <Link to="/reset-password">Apply reset token</Link> ·{' '}
            <Link to="/login">Log in</Link>
          </p>
        </section>
      ) : (
        <section className="card">
          <h1>Reset password</h1>
          <p className="muted">
            Paste your single-use reset token and choose a new password.
          </p>
          <form onSubmit={(ev) => void submitReset(ev)}>
            <label>
              Reset token
              <input
                value={token}
                onChange={(ev) => setToken(ev.target.value)}
                placeholder="Paste reset token"
                required
              />
            </label>
            <label>
              New password (min 8 characters, letters &amp; numbers)
              <input
                type="password"
                value={newPassword}
                minLength={8}
                onChange={(ev) => setNewPassword(ev.target.value)}
                autoComplete="new-password"
                required
              />
            </label>
            <label>
              Confirm new password
              <input
                type="password"
                value={confirmPassword}
                minLength={8}
                onChange={(ev) => setConfirmPassword(ev.target.value)}
                autoComplete="new-password"
                required
              />
            </label>
            <button type="submit" disabled={busy !== null}>
              {busy === 'reset' ? 'Updating…' : 'Set new password'}
            </button>
          </form>
          {resetMsg && <p className="banner banner-ok" role="status">{resetMsg}</p>}
          {error && <p className="error" role="alert">{error}</p>}
          <p className="muted">
            Need a new token? <Link to="/forgot-password">Request reset</Link> ·{' '}
            <Link to="/login">Log in</Link>
          </p>
        </section>
      )}
    </div>
  )
}
