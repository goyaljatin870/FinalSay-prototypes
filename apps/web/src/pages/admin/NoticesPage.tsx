import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, errorMessage, safeHttpUrl } from '../../api/client'
import type { AdminNotice, AdminNoticePage, AdminOfficialNoticeWrite, InstitutionOut } from '../../api/types'

const STATUSES = ['active', 'flagged', 'archived', 'rejected'] as const

export default function AdminNoticesPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const initialInstitutionId = searchParams.get('institution_id') ?? ''
  const [sources, setSources] = useState<InstitutionOut[]>([])
  const [items, setItems] = useState<AdminNotice[]>([])
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [institutionId, setInstitutionId] = useState(initialInstitutionId)
  const [status, setStatus] = useState('active')
  const [sort, setSort] = useState<'newest' | 'oldest' | 'title_asc' | 'student'>('newest')
  const [searchInput, setSearchInput] = useState('')
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busyId, setBusyId] = useState<number | null>(null)
  const [bulkBusy, setBulkBusy] = useState(false)
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [reviewNote, setReviewNote] = useState('')
  const [editingId, setEditingId] = useState<number | null>(null)
  const [noticeDraft, setNoticeDraft] = useState<AdminOfficialNoticeWrite>({
    institution_id: 0, title: '', text: '', source_url: '', published_date: '',
  })
  const [editDraft, setEditDraft] = useState({ title: '', text: '', source_url: '', published_date: '' })
  const [saving, setSaving] = useState(false)
  const pageSize = 25
  const loadSeqRef = useRef(0)

  useEffect(() => {
    const paramInstitutionId = searchParams.get('institution_id') ?? ''
    setInstitutionId((current) => {
      if (current === paramInstitutionId) return current
      setPage(1)
      return paramInstitutionId
    })
  }, [searchParams])

  useEffect(() => {
    let cancelled = false
    api.get<InstitutionOut[]>('/ingest/sources')
      .then((res) => {
        if (!cancelled) setSources(res.data)
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err))
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQuery((current) => {
        if (current === searchInput) return current
        setPage(1)
        return searchInput
      })
    }, 300)
    return () => window.clearTimeout(timer)
  }, [searchInput])

  const loadNotices = useCallback(async () => {
    const seq = ++loadSeqRef.current
    setLoading(true)
    setError('')
    try {
      const pageResponse = await api.get<AdminNoticePage>('/admin/notices', {
        params: {
          institution_id: institutionId || undefined,
          status: status || undefined,
          sort,
          q: query.trim() || undefined,
          page,
          page_size: pageSize,
        },
      })
      if (seq !== loadSeqRef.current) return
      setItems(pageResponse.data.items)
      setTotal(pageResponse.data.total)
      setSelectedIds([])
    } catch (err) {
      if (seq === loadSeqRef.current) setError(errorMessage(err))
    } finally {
      if (seq === loadSeqRef.current) setLoading(false)
    }
  }, [institutionId, page, query, sort, status])

  useEffect(() => {
    void loadNotices()
    return () => {
      loadSeqRef.current += 1
    }
  }, [loadNotices])

  const updateStatus = async (notice: AdminNotice, nextStatus: typeof STATUSES[number]) => {
    if (busyId !== null || bulkBusy) return
    setBusyId(notice.id)
    setError('')
    setMessage('')
    try {
      await api.patch<AdminNotice>(`/admin/notices/${notice.id}/review`, {
        status: nextStatus,
        note: reviewNote.trim() || notice.admin_review_note,
      })
      setMessage(`Updated notice #${notice.id} to ${nextStatus}.`)
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  const bulkUpdateStatus = async (nextStatus: typeof STATUSES[number]) => {
    if (bulkBusy || selectedIds.length === 0) return
    setBulkBusy(true)
    setError('')
    setMessage('')
    try {
      const res = await api.post<{ updated: number }>('/admin/notices/bulk-review', {
        notice_ids: selectedIds,
        status: nextStatus,
        note: reviewNote.trim() || null,
      })
      setMessage(`Updated ${res.data.updated} selected notices to ${nextStatus}.`)
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBulkBusy(false)
    }
  }

  const deleteNotice = async (notice: AdminNotice) => {
    if (busyId !== null || bulkBusy) return
    if (!window.confirm(`Delete official notice #${notice.id} (${notice.title || 'untitled'})?`)) return
    setBusyId(notice.id)
    setError('')
    setMessage('')
    try {
      const res = await api.delete<{ message: string }>(`/admin/notices/${notice.id}`)
      setMessage(res.data.message)
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  const exportCsv = async () => {
    setError('')
    try {
      const res = await api.get<Blob>('/admin/notices/export', {
        params: {
          institution_id: institutionId || undefined,
          status: status || undefined,
          sort,
          q: query.trim() || undefined,
        },
        responseType: 'blob',
      })
      const url = URL.createObjectURL(res.data)
      const link = document.createElement('a')
      link.href = url
      link.download = 'finalsay-official-notices.csv'
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  const toggleSelection = (id: number) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    )
  }

  const toggleSelectAll = () => {
    if (selectedIds.length === items.length) setSelectedIds([])
    else setSelectedIds(items.map((item) => item.id))
  }

  const createNotice = async (event: FormEvent) => {
    event.preventDefault()
    if (saving) return
    const trimmedTitle = noticeDraft.title.trim()
    const trimmedText = noticeDraft.text.trim()
    if (!noticeDraft.institution_id || trimmedTitle.length < 3 || !trimmedText) {
      setError('Institution, a title of at least 3 characters, and official content are required.')
      return
    }
    setSaving(true)
    setError('')
    try {
      await api.post('/admin/notices', {
        institution_id: noticeDraft.institution_id,
        title: trimmedTitle,
        text: trimmedText,
        source_url: noticeDraft.source_url?.trim() || null,
        published_date: noticeDraft.published_date?.trim() || null,
      })
      setNoticeDraft({ institution_id: 0, title: '', text: '', source_url: '', published_date: '' })
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  const beginEdit = (notice: AdminNotice) => {
    setEditingId(notice.id)
    setEditDraft({
      title: notice.title || '',
      text: notice.redacted_text || '',
      source_url: notice.source_url || '',
      published_date: notice.published_date || '',
    })
  }

  const saveRevision = async (notice: AdminNotice) => {
    if (busyId !== null) return
    const trimmedText = editDraft.text.trim()
    if (!trimmedText) {
      setError('Notice content cannot be empty.')
      return
    }
    setBusyId(notice.id)
    setError('')
    try {
      await api.put(`/admin/notices/${notice.id}/content`, {
        title: editDraft.title.trim() || null,
        text: trimmedText,
        source_url: editDraft.source_url.trim() || null,
        published_date: editDraft.published_date.trim() || null,
      })
      setEditingId(null)
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  const pageCount = Math.max(1, Math.ceil(total / pageSize))

  useEffect(() => {
    if (page > pageCount) {
      setPage(pageCount)
    }
  }, [page, pageCount])

  const onInstitutionFilterChange = (nextId: string) => {
    setInstitutionId(nextId)
    setPage(1)
    const nextParams = new URLSearchParams(searchParams)
    if (nextId) nextParams.set('institution_id', nextId)
    else nextParams.delete('institution_id')
    setSearchParams(nextParams, { replace: true })
  }

  return (
    <div className="stack">
      <section className="card">
        <h1>Official notice review</h1>
        <p className="muted">Check what the source published and flag, archive, or reject records that need attention. Removed notices stay in the audit history.</p>
        <form className="row" onSubmit={(event) => { event.preventDefault(); setPage(1); setQuery(searchInput) }}>
          <label>
            Institution
            <select value={institutionId} onChange={(event) => onInstitutionFilterChange(event.target.value)}>
              <option value="">All institutions</option>
              {sources.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
            </select>
          </label>
          <label>
            Review status
            <select value={status} onChange={(event) => { setStatus(event.target.value); setPage(1) }}>
              <option value="">All statuses</option>
              {STATUSES.map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
          </label>
          <label>
            Sort
            <select
              value={sort}
              onChange={(event) => {
                setSort(event.target.value as 'newest' | 'oldest' | 'title_asc' | 'student')
                setPage(1)
              }}
            >
              <option value="newest">Newest first</option>
              <option value="student">Student feed (current and active)</option>
              <option value="oldest">Oldest first</option>
              <option value="title_asc">Title A–Z</option>
            </select>
          </label>
          <label>
            Search
            <input value={searchInput} onChange={(event) => setSearchInput(event.target.value)} placeholder="Title or notice text" />
          </label>
          <button type="submit" disabled={loading}>Search</button>
          <button type="button" className="btn-secondary" disabled={loading} onClick={() => void exportCsv()}>
            Export CSV
          </button>
        </form>
        <div className="row" style={{ marginTop: '0.75rem' }}>
          <label className="grow">
            Optional review note (applied to status changes)
            <input
              value={reviewNote}
              onChange={(event) => setReviewNote(event.target.value)}
              maxLength={1000}
              placeholder="Reason for flagging, archiving, or restoring"
            />
          </label>
        </div>
        {selectedIds.length > 0 && (
          <div className="banner row" role="region" aria-label="Bulk actions">
            <strong>{selectedIds.length} selected</strong>
            {STATUSES.map((value) => (
              <button
                key={value}
                type="button"
                className="btn-secondary"
                disabled={bulkBusy}
                onClick={() => void bulkUpdateStatus(value)}
              >
                Mark {value}
              </button>
            ))}
          </div>
        )}
        {message && <p className="banner banner-ok" role="status">{message}</p>}
        {error && <p className="error" role="alert">{error}</p>}
        <details className="admin-create-notice">
          <summary>Publish an official notice</summary>
          <form className="stack-sm" onSubmit={(event) => void createNotice(event)}>
            <label>Institution<select required value={noticeDraft.institution_id || ''} onChange={(event) => setNoticeDraft((draft) => ({ ...draft, institution_id: Number(event.target.value) }))}>
              <option value="">Choose institution</option>
              {sources.filter((source) => source.active && source.scrape_type !== 'fixture').map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
            </select></label>
            <label>Notice title<input required minLength={3} maxLength={500} value={noticeDraft.title} onChange={(event) => setNoticeDraft((draft) => ({ ...draft, title: event.target.value }))} /></label>
            <label>Official content<textarea required rows={7} maxLength={100000} value={noticeDraft.text} onChange={(event) => setNoticeDraft((draft) => ({ ...draft, text: event.target.value }))} /></label>
            <div className="row">
              <label>Publication date<input value={noticeDraft.published_date || ''} onChange={(event) => setNoticeDraft((draft) => ({ ...draft, published_date: event.target.value }))} placeholder="e.g. 12 Nov 2026" /></label>
              <label>Official source URL<input type="url" value={noticeDraft.source_url || ''} onChange={(event) => setNoticeDraft((draft) => ({ ...draft, source_url: event.target.value }))} /></label>
            </div>
            <button type="submit" disabled={saving || !noticeDraft.institution_id || noticeDraft.text.trim().length === 0}>{saving ? 'Publishing…' : 'Publish notice'}</button>
          </form>
        </details>
        <p className="muted">{loading ? 'Loading notices…' : `${total} notices · page ${page} of ${pageCount}`}</p>
        {loading && items.length === 0 ? <p className="muted">Loading notices…</p> : items.length === 0 ? <p className="muted">No notices match these filters.</p> : (
          <div className="table-scroll">
            <table>
              <thead><tr><th><input type="checkbox" aria-label="Select all notices on page" checked={items.length > 0 && selectedIds.length === items.length} onChange={toggleSelectAll} /></th><th>Notice</th><th>Source status</th><th>Review status</th><th>Published</th><th>Retrieved</th><th>Actions</th></tr></thead>
              <tbody>{items.map((notice) => (
                <tr key={notice.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Select notice #${notice.id}`}
                      checked={selectedIds.includes(notice.id)}
                      onChange={() => toggleSelection(notice.id)}
                    />
                  </td>
                  <td>
                    <strong>{notice.title || `Official notice #${notice.id}`}</strong>
                    <div className="muted">{sources.find((source) => source.id === notice.institution_id)?.name || `Institution #${notice.institution_id ?? '—'}`} · #{notice.id}</div>
                    {(() => {
                      const href = safeHttpUrl(notice.source_url)
                      return href ? <a href={href} target="_blank" rel="noreferrer">Open source ↗</a> : null
                    })()}
                    {editingId === notice.id ? (
                      <div className="stack-sm admin-notice-editor">
                        <label>Title<input value={editDraft.title} onChange={(event) => setEditDraft((draft) => ({ ...draft, title: event.target.value }))} /></label>
                        <label>Content<textarea rows={6} value={editDraft.text} onChange={(event) => setEditDraft((draft) => ({ ...draft, text: event.target.value }))} /></label>
                        <label>Publication date<input value={editDraft.published_date} onChange={(event) => setEditDraft((draft) => ({ ...draft, published_date: event.target.value }))} /></label>
                        <label>Official source URL<input value={editDraft.source_url} onChange={(event) => setEditDraft((draft) => ({ ...draft, source_url: event.target.value }))} /></label>
                        <div className="row"><button type="button" disabled={busyId === notice.id} onClick={() => void saveRevision(notice)}>{busyId === notice.id ? 'Saving…' : 'Save new version'}</button><button type="button" className="btn-secondary" onClick={() => setEditingId(null)}>Cancel</button></div>
                      </div>
                    ) : notice.is_current ? <button type="button" className="btn-secondary" onClick={() => beginEdit(notice)}>Edit content</button> : <span className="muted">Historical version</span>}
                    <details><summary>Redacted notice text</summary><pre className="pre">{notice.redacted_text || 'No extracted text is stored.'}</pre></details>
                    {notice.admin_review_note && <div className="muted">Review note: {notice.admin_review_note}</div>}
                  </td>
                  <td>{notice.source_state}{notice.source_removed_at && <div className="muted">Removed {new Date(notice.source_removed_at).toLocaleString()}</div>}</td>
                  <td>{notice.admin_status}</td>
                  <td>{notice.published_date || '—'}</td>
                  <td>{notice.retrieved_at ? new Date(notice.retrieved_at).toLocaleString() : '—'}</td>
                  <td><div className="stack-sm">
                    {STATUSES.filter((value) => value !== notice.admin_status).map((value) => (
                      <button key={value} type="button" disabled={busyId === notice.id} onClick={() => void updateStatus(notice, value)}>
                        {busyId === notice.id ? 'Saving…' : value === 'active' ? 'Keep active' : value[0].toUpperCase() + value.slice(1)}
                      </button>
                    ))}
                    <button type="button" className="btn-secondary" disabled={busyId === notice.id} onClick={() => void deleteNotice(notice)}>
                      Delete
                    </button>
                  </div></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
        <div className="row">
          <button type="button" disabled={loading || page <= 1} onClick={() => setPage((value) => value - 1)}>Previous</button>
          <button type="button" disabled={loading || page >= pageCount} onClick={() => setPage((value) => value + 1)}>Next</button>
        </div>
      </section>
    </div>
  )
}
