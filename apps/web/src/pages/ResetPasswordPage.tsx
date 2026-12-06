import { useEffect, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, errorMessage, warmBackend } from '../api/client'

export default function ResetPasswordPage() {
  const [searchParams] = useSearchParams()
  const initialToken = searchParams.get('token') ?? ''
  const [email, setEmail] = useState('')
  const [token, setToken] = useState(initialToken)
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [requestMsg, setRequestMsg] = useState('')
  const [resetMsg, setResetMsg] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<'request' | 'reset' | null>(null)

  useEffect(() => {
    warmBackend()
  }, [])

  const requestReset = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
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
    if (newPassword.length < 6 || !newPassword.trim()) {
      setError('New password must be at least 6 non-whitespace characters.')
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
    <div className="narrow">
      <section className="card">
        <h1>Reset password</h1>
        <p className="muted">
          Request a single-use password reset token or apply an existing token below.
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
          <button type="submit" disabled={busy !== null}>
            {busy === 'request' ? 'Requesting…' : 'Request reset'}
          </button>
        </form>
        {requestMsg && <p className="banner banner-ok" role="status">{requestMsg}</p>}
      </section>

      <section className="card">
        <h2>Apply reset token</h2>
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
            New password (min 8 characters, letters & numbers)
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
              minLength={6}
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
          Back to <Link to="/login">Log in</Link>
        </p>
      </section>
    </div>
  )
}
