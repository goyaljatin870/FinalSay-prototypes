import { useState, type FormEvent } from 'react'
import { errorMessage } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useInstitutions } from '../hooks/useInstitutions'

export default function ProfilePage() {
  const { user, updateProfile, changePassword } = useAuth()
  const isStudent = user?.role === 'student'
  const { institutions } = useInstitutions(isStudent)

  const [displayName, setDisplayName] = useState(user?.display_name ?? '')
  const [institutionId, setInstitutionId] = useState(user?.institution_id?.toString() ?? '')
  const [profileMsg, setProfileMsg] = useState('')
  const [profileError, setProfileError] = useState('')
  const [profileBusy, setProfileBusy] = useState(false)

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwMsg, setPwMsg] = useState('')
  const [pwError, setPwError] = useState('')
  const [pwBusy, setPwBusy] = useState(false)

  if (!user) return null

  const saveProfile = async (ev: FormEvent) => {
    ev.preventDefault()
    if (profileBusy) return
    const trimmed = displayName.trim()
    if (!trimmed) {
      setProfileError('Display name cannot be empty.')
      return
    }
    setProfileBusy(true)
    setProfileError('')
    setProfileMsg('')
    try {
      await updateProfile({
        display_name: trimmed,
        ...(isStudent && institutionId ? { institution_id: Number(institutionId) } : {}),
      })
      setProfileMsg('Profile saved.')
    } catch (err) {
      setProfileError(errorMessage(err))
    } finally {
      setProfileBusy(false)
    }
  }

  const updatePw = async (ev: FormEvent) => {
    ev.preventDefault()
    if (pwBusy) return
    if (!currentPassword) {
      setPwError('Enter your current password.')
      return
    }
    if (newPassword.length < 8 || !/[A-Za-z]/.test(newPassword) || !/[0-9]/.test(newPassword)) {
      setPwError('New password must be at least 8 characters and include letters and numbers.')
      return
    }
    if (newPassword !== confirmPassword) {
      setPwError('New passwords do not match.')
      return
    }
    setPwBusy(true)
    setPwError('')
    setPwMsg('')
    try {
      await changePassword(currentPassword, newPassword)
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setPwMsg('Password changed successfully.')
    } catch (err) {
      setPwError(errorMessage(err))
    } finally {
      setPwBusy(false)
    }
  }

  return (
    <div className="narrow">
      <section className="card">
        <p className="eyebrow">Account</p>
        <h1>Profile & security</h1>
        <dl className="kv">
          <dt>Email</dt><dd>{user.email}</dd>
          <dt>Role</dt><dd>{user.role}</dd>
          <dt>Account status</dt><dd>{user.active === false ? 'Inactive' : 'Active'}</dd>
        </dl>
        <form onSubmit={(ev) => void saveProfile(ev)}>
          <label>
            Display name
            <input
              value={displayName}
              onChange={(ev) => setDisplayName(ev.target.value)}
              maxLength={120}
              required
            />
          </label>
          {isStudent && institutions.length > 0 && (
            <label>
              Default college
              <select
                value={institutionId}
                onChange={(ev) => setInstitutionId(ev.target.value)}
                required
              >
                <option value="">Choose your college</option>
                {institutions.map((inst) => (
                  <option key={inst.id} value={inst.id}>
                    {inst.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {profileError && <p className="error" role="alert">{profileError}</p>}
          {profileMsg && <p className="banner banner-ok" role="status">{profileMsg}</p>}
          <button type="submit" disabled={profileBusy}>
            {profileBusy ? 'Saving…' : 'Save profile'}
          </button>
        </form>
      </section>

      <section className="card">
        <h2>Change password</h2>
        <form onSubmit={(ev) => void updatePw(ev)}>
          <label>
            Current password
            <input
              type="password"
              value={currentPassword}
              onChange={(ev) => setCurrentPassword(ev.target.value)}
              autoComplete="current-password"
              required
            />
          </label>
          <label>
            New password (min 6 characters)
            <input
              type="password"
              value={newPassword}
              minLength={6}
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
          {pwError && <p className="error" role="alert">{pwError}</p>}
          {pwMsg && <p className="banner banner-ok" role="status">{pwMsg}</p>}
          <button type="submit" disabled={pwBusy}>
            {pwBusy ? 'Updating…' : 'Update password'}
          </button>
        </form>
      </section>
    </div>
  )
}
