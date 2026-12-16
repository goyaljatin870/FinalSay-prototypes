import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage, safeHttpUrl } from '../../api/client'
import type { InstitutionOut, NoticeDetail, NoticeSummary } from '../../api/types'

// Issuers can publish only for institutions explicitly granted by an admin.
export default function PublishPage() {
  const [text, setText] = useState('')
  const [institutions, setInstitutions] = useState<InstitutionOut[]>([])
  const [institutionId, setInstitutionId] = useState('')
  const [sourceUrl, setSourceUrl] = useState('')
  const [published, setPublished] = useState<NoticeDetail | null>(null)
  const [recentPublished, setRecentPublished] = useState<NoticeSummary[]>([])
  const [loadingInstitutions, setLoadingInstitutions] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const loadRecent = useCallback(async () => {
    try {
      const res = await api.get<NoticeSummary[]>('/issuer/published')
      setRecentPublished(res.data)
    } catch {
      // Non-critical list; keep publish form usable.
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    setLoadingInstitutions(true)
    api.get<InstitutionOut[]>('/issuer/institutions')
      .then((res) => {
        if (cancelled) return
        setInstitutions(res.data)
        if (res.data.length === 1) {
          setInstitutionId((current) => current || String(res.data[0].id))
        }
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err))
      })
      .finally(() => {
        if (!cancelled) setLoadingInstitutions(false)
      })
    void loadRecent()
    return () => {
      cancelled = true
    }
  }, [loadRecent])

  const onSubmit = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (busy) return
    const trimmedText = text.trim()
    if (!trimmedText) {
      setError('Notice text is required.')
      return
    }
    setError('')
    setPublished(null)
    setBusy(true)
    try {
      const res = await api.post<NoticeDetail>('/issuer/publish', {
        text: trimmedText,
        institution_id: institutionId ? Number(institutionId) : null,
        source_url: sourceUrl.trim() || null,
      })
      setPublished(res.data)
      setText('')
      setSourceUrl('')
      void loadRecent()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack">
      <div className="card">
        <h1>Publish official notice</h1>
        <p className="muted">
          Publish a notice for an institution granted to your account. The notice uses
          the same extraction and SHA-256 provenance pipeline as fetched notices.
        </p>
        <form onSubmit={onSubmit}>
          <label>
            Notice text
            <textarea
              rows={8}
              value={text}
              onChange={(ev) => setText(ev.target.value)}
              placeholder="Enter the official notice text…"
              required
            />
          </label>
          <label>
            Institution
            <select value={institutionId} onChange={(ev) => setInstitutionId(ev.target.value)} required>
              <option value="">Select institution</option>
              {institutions.map((institution) => (
                <option key={institution.id} value={institution.id}>{institution.name}</option>
              ))}
            </select>
          </label>
          <label>
            Source URL (optional)
            <input value={sourceUrl} onChange={(ev) => setSourceUrl(ev.target.value)} />
          </label>
          {error && <p className="error">{error}</p>}
          <button type="submit" disabled={busy || loadingInstitutions || institutions.length === 0}>
            {busy ? 'Publishing…' : 'Publish'}
          </button>
        </form>
        {!loadingInstitutions && institutions.length === 0 && !error && (
          <p className="muted">No institution has been granted to this issuer yet. Ask an administrator to add a publishing grant.</p>
        )}
      </div>

      {published && (
        <div className="card">
          <h2>Published notice #{published.id}</h2>
          <dl className="kv">
            <dt>Issuer</dt>
            <dd>{published.issuer ?? '—'}</dd>
            <dt>Date</dt>
            <dd>{published.notice_date ?? '—'}</dd>
            <dt>Deadline</dt>
            <dd>{published.deadline ?? '—'}</dd>
            <dt>Audience</dt>
            <dd>{published.audience ?? '—'}</dd>
            <dt>SHA-256</dt>
            <dd className="mono">{published.sha256 ?? '—'}</dd>
          </dl>
          {published.redacted_text && <pre className="pre">{published.redacted_text}</pre>}
        </div>
      )}

      {recentPublished.length > 0 && (
        <section className="card">
          <h2>Recently published notices</h2>
          <div className="table-scroll">
            <table>
              <thead>
                <tr><th>ID</th><th>Title / Issuer</th><th>Version</th><th>Published</th><th>Source</th></tr>
              </thead>
              <tbody>
                {recentPublished.map((item) => {
                  const href = safeHttpUrl(item.source_url)
                  return (
                    <tr key={item.id}>
                      <td>#{item.id}</td>
                      <td>{item.title || item.issuer || 'Official notice'}</td>
                      <td>v{item.version_no}</td>
                      <td>{item.retrieved_at ? new Date(item.retrieved_at).toLocaleString() : '—'}</td>
                      <td>{href ? <a href={href} target="_blank" rel="noreferrer">Open ↗</a> : '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  )
}
