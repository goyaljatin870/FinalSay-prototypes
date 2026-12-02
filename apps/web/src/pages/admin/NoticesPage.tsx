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
  const [searchInput, setSearchInput] = useState('')
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState<number | null>(null)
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
          q: query.trim() || undefined,
          page,
          page_size: pageSize,
        },
      })
      if (seq !== loadSeqRef.current) return
      setItems(pageResponse.data.items)
      setTotal(pageResponse.data.total)
    } catch (err) {
      if (seq === loadSeqRef.current) setError(errorMessage(err))
    } finally {
      if (seq === loadSeqRef.current) setLoading(false)
    }
  }, [institutionId, page, query, status])

  useEffect(() => {
    void loadNotices()
    return () => {
      loadSeqRef.current += 1
    }
  }, [loadNotices])

  const updateStatus = async (notice: AdminNotice, nextStatus: typeof STATUSES[number]) => {
    if (busyId !== null) return
    setBusyId(notice.id)
    setError('')
    try {
      await api.patch<AdminNotice>(`/admin/notices/${notice.id}/review`, {
        status: nextStatus,
        note: notice.admin_review_note,
      })
      await loadNotices()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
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
            Search
            <input value={searchInput} onChange={(event) => setSearchInput(event.target.value)} placeholder="Title or notice text" />
          </label>
          <button type="submit" disabled={loading}>Search</button>
        </form>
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
              <thead><tr><th>Notice</th><th>Source status</th><th>Review status</th><th>Published</th><th>Retrieved</th><th>Actions</th></tr></thead>
              <tbody>{items.map((notice) => (
                <tr key={notice.id}>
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
