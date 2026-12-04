import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import type { AdminUser, AdminUserPage, Role } from '../../api/types'

const ROLES: Role[] = ['student', 'reviewer', 'issuer', 'admin']

export default function UsersPage() {
  const { user: currentUser } = useAuth()
  const [items, setItems] = useState<AdminUser[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [searchInput, setSearchInput] = useState('')
  const [query, setQuery] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [activeFilter, setActiveFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const pageSize = 25

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await api.get<AdminUserPage>('/admin/users', {
        params: {
          q: query.trim() || undefined,
          role: roleFilter || undefined,
          active: activeFilter === '' ? undefined : activeFilter === 'true',
          page,
          page_size: pageSize,
        },
      })
      setItems(res.data.items)
      setTotal(res.data.total)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }, [activeFilter, page, query, roleFilter])

  useEffect(() => {
    void load()
  }, [load])

  const applySearch = (ev: FormEvent) => {
    ev.preventDefault()
    setPage(1)
    setQuery(searchInput)
  }

  const updateUser = async (target: AdminUser, patch: { active?: boolean; role?: Role }) => {
    if (busyId !== null) return
    setBusyId(target.id)
    setError('')
    setMessage('')
    try {
      const res = await api.patch<AdminUser>(`/admin/users/${target.id}`, patch)
      setItems((prev) => prev.map((item) => (item.id === target.id ? res.data : item)))
      setMessage(`Updated ${res.data.email}.`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  const pageCount = Math.max(1, Math.ceil(total / pageSize))

  return (
    <div className="stack">
      <section className="card">
        <p className="eyebrow">Access control</p>
        <h1>User management</h1>
        <p className="muted">
          Search registered students and staff accounts, inspect college assignments, and manage active status or roles.
        </p>
        <form className="row" onSubmit={applySearch}>
          <label>
            Search users
            <input
              value={searchInput}
              onChange={(ev) => setSearchInput(ev.target.value)}
              placeholder="Email or display name"
            />
          </label>
          <label>
            Role
            <select
              value={roleFilter}
              onChange={(ev) => {
                setRoleFilter(ev.target.value)
                setPage(1)
              }}
            >
              <option value="">All roles</option>
              {ROLES.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
          </label>
          <label>
            Status
            <select
              value={activeFilter}
              onChange={(ev) => {
                setActiveFilter(ev.target.value)
                setPage(1)
              }}
            >
              <option value="">All statuses</option>
              <option value="true">Active</option>
              <option value="false">Inactive</option>
            </select>
          </label>
          <button type="submit" disabled={loading}>Search</button>
        </form>
        {message && <p className="banner banner-ok" role="status">{message}</p>}
        {error && <p className="error" role="alert">{error}</p>}
        <p className="muted">{loading ? 'Loading users…' : `${total} accounts · page ${page} of ${pageCount}`}</p>
        {loading && items.length === 0 ? (
          <p className="muted">Loading users…</p>
        ) : items.length === 0 ? (
          <p className="muted">No user accounts match these filters.</p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>User</th>
                  <th>Role</th>
                  <th>College</th>
                  <th>Status</th>
                  <th>Created</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((u) => {
                  const isSelf = currentUser?.id === u.id
                  return (
                    <tr key={u.id}>
                      <td>
                        <strong>{u.display_name || u.email}</strong>
                        <div className="muted">{u.email} · #{u.id}</div>
                      </td>
                      <td>
                        <select
                          aria-label={`Role for ${u.email}`}
                          value={u.role}
                          disabled={busyId === u.id || isSelf}
                          onChange={(ev) => void updateUser(u, { role: ev.target.value as Role })}
                        >
                          {ROLES.map((r) => (
                            <option key={r} value={r}>{r}</option>
                          ))}
                        </select>
                      </td>
                      <td>{u.institution_name ?? '—'}</td>
                      <td>{u.active ? 'Active' : 'Inactive'}</td>
                      <td>{u.created_at ? new Date(u.created_at).toLocaleDateString() : '—'}</td>
                      <td>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busyId === u.id || isSelf}
                          onClick={() => void updateUser(u, { active: !u.active })}
                        >
                          {u.active ? 'Deactivate' : 'Activate'}
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="row" style={{ marginTop: '1rem' }}>
          <button type="button" className="btn-secondary" disabled={loading || page <= 1} onClick={() => setPage((p) => p - 1)}>
            Previous
          </button>
          <button type="button" className="btn-secondary" disabled={loading || page >= pageCount} onClick={() => setPage((p) => p + 1)}>
            Next
          </button>
        </div>
      </section>
    </div>
  )
}
