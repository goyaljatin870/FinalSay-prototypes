import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, errorMessage, SUBMIT_TIMEOUT_MS } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import { saveResult } from '../../api/resultCache'
import { useInstitutions } from '../../hooks/useInstitutions'
import type { ComparisonResponse, ExtractPreviewResponse } from '../../api/types'

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

// Student submission: paste text and/or upload a PDF/image. Posts multipart to
// /api/ingest/submit and navigates to the result once classified.
export default function SubmitPage() {
  const { user } = useAuth()
  const navigate = useNavigate()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const {
    institutions,
    loading: loadingInstitution,
    error: institutionLoadError,
  } = useInstitutions(Boolean(user?.institution_id))
  const institution =
    institutions.find((item) => item.id === user?.institution_id) ?? null
  const [error, setError] = useState('')
  const [extractInfo, setExtractInfo] = useState('')
  const [busy, setBusy] = useState(false)
  const [extracting, setExtracting] = useState(false)
  const [uploadProgress, setUploadProgress] = useState<number | null>(null)
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)

  useEffect(() => {
    if (!file || !file.type.startsWith('image/')) {
      setPreviewUrl(null)
      return
    }
    const url = URL.createObjectURL(file)
    setPreviewUrl(url)
    return () => URL.revokeObjectURL(url)
  }, [file])

  const clearSelectedFile = () => {
    setFile(null)
    if (fileInputRef.current) {
      fileInputRef.current.value = ''
    }
  }

  const onExtractPreview = async () => {
    if (!file || extracting || busy) return
    if (file.size > 20 * 1024 * 1024) {
      setError('Uploaded file must be 20 MB or smaller.')
      return
    }
    setError('')
    setExtractInfo('')
    setExtracting(true)
    setUploadProgress(0)
    try {
      const form = new FormData()
      form.append('file', file)
      const res = await api.post<ExtractPreviewResponse>('/ingest/extract-preview', form, {
        timeout: SUBMIT_TIMEOUT_MS,
        onUploadProgress: (evt) => {
          if (evt.total) setUploadProgress(Math.round((evt.loaded * 100) / evt.total))
        },
      })
      setText(res.data.extracted_text)
      setExtractInfo(
        `Extracted ${res.data.character_count.toLocaleString()} characters via ${res.data.extraction_method}. You can edit the text below before comparing.`,
      )
      clearSelectedFile()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setExtracting(false)
      setUploadProgress(null)
    }
  }

  const onSubmit = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (busy || extracting) return
    setError('')
    setExtractInfo('')
    const trimmed = text.trim()
    if (!trimmed && !file) {
      setError('Provide pasted text or upload a PDF/image.')
      return
    }
    if (trimmed && file) {
      setError('Submit either pasted text OR an uploaded file (or click "Extract & review text" first).')
      return
    }
    if (file && file.size > 20 * 1024 * 1024) {
      setError('Uploaded file must be 20 MB or smaller.')
      return
    }
    setBusy(true)
    setUploadProgress(file ? 0 : null)
    try {
      const form = new FormData()
      if (trimmed) form.append('text', trimmed)
      if (file) form.append('file', file)
      if (user?.institution_id) form.append('institution_id', String(user.institution_id))
      const res = await api.post<ComparisonResponse>('/ingest/submit', form, {
        timeout: SUBMIT_TIMEOUT_MS,
        onUploadProgress: (evt) => {
          if (file && evt.total) setUploadProgress(Math.round((evt.loaded * 100) / evt.total))
        },
      })
      saveResult(res.data, user?.id)
      navigate(`/result/${res.data.submission_id}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
      setUploadProgress(null)
    }
  }

  return (
    <div className="submit-page">
      <section className="card submit-form-card">
        <div className="submit-card-top">
          <div className="submit-form-heading">
            <div>
              <p className="eyebrow">Official source comparison</p>
              <h1>Check a notice</h1>
              <p className="muted submit-form-description">
                Paste a message or add a document to compare it with your college’s official updates.
              </p>
            </div>
          </div>
          <div className="submit-mini-art" aria-hidden="true">
            <svg viewBox="0 0 250 150" role="presentation" xmlns="http://www.w3.org/2000/svg">
              <rect width="250" height="150" rx="18" fill="#f3efe7" />
              <path d="M0 113c42-19 76-5 108 7s86 15 142-8v38H0z" fill="#e7dfd1" />
              <path d="M157 70h75M164 70V36h61v34M155 36l39-23 40 23" fill="#e8e1d4" stroke="#aa9c84" strokeLinejoin="round" strokeWidth="2" />
              <path d="M175 70V48h10v22M197 70V43h10v27M219 70V48h8" fill="none" stroke="#aa9c84" strokeWidth="2" />
              <g transform="rotate(-5 83 86)">
                <rect x="36" y="35" width="98" height="98" rx="8" fill="#fffefa" stroke="#d4c9b6" strokeWidth="1.5" />
                <path d="M49 53h48M49 64h69M49 75h57M49 93h63M49 104h42" stroke="#c9bda8" strokeLinecap="round" strokeWidth="4" />
                <circle cx="112" cy="113" r="11" fill="#f1ece1" stroke="#c5b79f" strokeWidth="1.5" />
                <path d="m107 113 4 4 7-9" fill="none" stroke="#80745e" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2.5" />
              </g>
              <circle cx="181" cy="103" r="21" fill="#f7f4ed" fillOpacity=".92" stroke="#897e69" strokeWidth="4" />
              <path d="m196 119 16 17m-39-33 5 5 10-11" fill="none" stroke="#897e69" strokeLinecap="round" strokeLinejoin="round" strokeWidth="5" />
            </svg>
          </div>
        </div>
        <div className="institution-context">
          <span className="institution-context-label">Your comparison source</span>
          {loadingInstitution ? (
            <span className="institution-loading" role="status">Finding your college’s official record…</span>
          ) : institution ? (
            <>
              <strong>{institution.name}</strong>
              <span className="institution-count">{institution.current_notice_count.toLocaleString()} current notices</span>
              <span className="muted" style={{ fontSize: '0.82rem' }}>
                {institution.last_successful_sync_at
                  ? `Last synced ${new Date(institution.last_successful_sync_at).toLocaleString()}`
                  : 'Sync timestamp unavailable'}
              </span>
              <Link to="/notices">Browse source</Link>
            </>
          ) : (
            <span className="error">Your selected college is unavailable. Choose another college in the header.</span>
          )}
        </div>
        {institution && institution.is_stale && (
          <p className="banner banner-warn" role="status" style={{ marginTop: '0.5rem' }}>
            Official source sync for {institution.name} has not succeeded in over 24 hours. Recent updates may not be reflected yet.
          </p>
        )}
        {institution && institution.current_notice_count === 0 && (
          <p className="institution-empty" role="status">
            There are no current official notices for {institution.name} yet, so we can’t
            compare a submission against it.
          </p>
        )}
        <form className="submit-form" onSubmit={onSubmit}>
          <label>
            Notice text{' '}
            <span className="form-optional">
              {text.length.toLocaleString()} / 100,000 characters
            </span>
            <textarea
              rows={5}
              maxLength={100000}
              className="submit-textarea"
              value={text}
              placeholder={'Paste the notice text here…\n\nInclude its title, date, and any changed details if available.'}
              onChange={(ev) => setText(ev.target.value)}
            />
          </label>
          <label>
            Add a document <span className="form-optional">Optional · PDF or image (max 20 MB)</span>
            <input
              ref={fileInputRef}
              className="submit-file"
              type="file"
              accept=".pdf,.png,.jpg,.jpeg,.gif,.webp,application/pdf,image/png,image/jpeg,image/gif,image/webp"
              onChange={(ev) => {
                setError('')
                setFile(ev.target.files?.[0] ?? null)
              }}
            />
          </label>
          {file && (
            <div className="stack-sm">
              <div className="submit-file-preview" role="status">
                <div className="submit-file-meta">
                  <span className="tag">
                    {file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf') ? 'PDF' : 'IMAGE'}
                  </span>
                  <div>
                    <strong>{file.name}</strong>
                    <span className="muted"> · {formatFileSize(file.size)}</span>
                  </div>
                </div>
                <div className="row">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy || extracting}
                    onClick={() => void onExtractPreview()}
                  >
                    {extracting ? 'Extracting text…' : 'Extract & review text'}
                  </button>
                  <button type="button" className="btn-secondary" disabled={busy || extracting} onClick={clearSelectedFile}>
                    Remove file
                  </button>
                </div>
              </div>
              {previewUrl && (
                <img
                  src={previewUrl}
                  alt={`Preview of ${file.name}`}
                  className="doc-preview-frame"
                />
              )}
            </div>
          )}
          {uploadProgress !== null && (
            <div className="stack-sm" role="status" aria-label={`Upload progress ${uploadProgress}%`}>
              <div className="progress-track">
                <div className="progress-fill" style={{ width: `${uploadProgress}%` }} />
              </div>
              <span className="muted">
                {uploadProgress < 100 ? `Uploading (${uploadProgress}%)…` : 'Processing document…'}
              </span>
            </div>
          )}
          {extractInfo && <p className="banner banner-ok" role="status">{extractInfo}</p>}
          {(error || institutionLoadError) && (
            <p className="error" role="alert">{error || institutionLoadError}</p>
          )}
          <div className="submit-actions">
            <button
              type="submit"
              disabled={busy || loadingInstitution || !institution || institution.current_notice_count === 0}
            >
              {busy ? 'Analyzing…' : 'Compare this notice'}
            </button>
            <span>
              Compared with your selected college’s current official notices ·{' '}
              <Link to="/history">View my verification history</Link>
            </span>
          </div>
        </form>
      </section>
    </div>
  )
}
