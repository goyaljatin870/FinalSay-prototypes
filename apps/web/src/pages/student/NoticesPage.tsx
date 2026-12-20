import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, Navigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../../auth/AuthContext'
import { api, errorMessage, safeHttpUrl } from '../../api/client'
import type { NoticeDetail, StudentNoticeFeed, StudentNoticeItem } from '../../api/types'
import { useNoticeFollows } from '../../hooks/useNoticeFollows'

const PAGE_SIZE = 20

function formatMonth(value: string): string {
  const [year, month] = value.split('-').map(Number)
  return new Intl.DateTimeFormat('en-IN', {
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(Date.UTC(year, month - 1, 1)))
}

function formatPublishedDate(notice: StudentNoticeItem): string {
  if (!notice.published_on) return 'Date unavailable'
  return new Intl.DateTimeFormat('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(`${notice.published_on}T00:00:00Z`))
}

function NoticeDetailCard({
  detail,
  isStudent,
  following,
  followBusy,
  onToggleFollow,
  onClose,
}: {
  detail: NoticeDetail
  isStudent: boolean
  following: boolean
  followBusy: boolean
  onToggleFollow: (id: number) => void
  onClose?: () => void
}) {
  return (
    <section className="card notice-detail-card" aria-label="Notice details">
      <div className="notice-browser-head">
        <div>
          <p className="eyebrow">Official source detail</p>
          <h2>{detail.title || `Notice #${detail.id}`}</h2>
        </div>
        <div className="row">
          {isStudent && (
            <button
              type="button"
              className="btn-secondary"
              disabled={followBusy}
              onClick={() => onToggleFollow(detail.id)}
            >
              {followBusy ? 'Saving…' : following ? 'Following' : 'Follow notice'}
            </button>
          )}
          {onClose && (
            <button type="button" className="btn-secondary" onClick={onClose}>
              Close
            </button>
          )}
        </div>
      </div>
      <dl className="kv">
        <dt>Issuer</dt><dd>{detail.issuer ?? '—'}</dd>
        <dt>Notice date</dt><dd>{detail.notice_date ?? '—'}</dd>
        <dt>Publication date</dt><dd>{detail.published_date ?? 'Not listed by the source'}</dd>
        <dt>Deadline</dt><dd>{detail.deadline ?? '—'}</dd>
        <dt>Audience</dt><dd>{detail.audience ?? '—'}</dd>
        <dt>Action</dt><dd>{detail.action ?? '—'}</dd>
        <dt>Source</dt>
        <dd>
          {(() => {
            const href = safeHttpUrl(detail.source_url)
            return href ? <a href={href} target="_blank" rel="noreferrer">Open official source</a> : '—'
          })()}
        </dd>
        <dt>SHA-256</dt><dd className="mono">{detail.sha256 ?? '—'}</dd>
      </dl>
      {detail.redacted_text && <pre className="pre">{detail.redacted_text}</pre>}
    </section>
  )
}

export default function NoticesPage() {
  const { user } = useAuth()
  const isStudent = user?.role === 'student'
  const institutionId = user?.institution_id ?? null
  const [searchParams, setSearchParams] = useSearchParams()
  const month = searchParams.get('month') ?? ''
  const query = searchParams.get('q') ?? ''
  const noticeParam = searchParams.get('notice')
  const parsedPage = Number(searchParams.get('page') ?? '1')
  const page = Number.isInteger(parsedPage) && parsedPage > 0 ? parsedPage : 1
  const [searchInput, setSearchInput] = useState(query)
  const [feed, setFeed] = useState<StudentNoticeFeed | null>(null)
  const [selected, setSelected] = useState<NoticeDetail | null>(null)
  const [detailLoadingId, setDetailLoadingId] = useState<number | null>(null)
  const [detailError, setDetailError] = useState('')
  const [detailErrorId, setDetailErrorId] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [reloadCount, setReloadCount] = useState(0)
  const { noticeIds, busyIds, toggle: toggleFollow } = useNoticeFollows(isStudent)
  const [followError, setFollowError] = useState('')
  const detailRequestSeq = useRef(0)

  useEffect(() => {
    if (!isStudent) return
    let current = true
    setLoading(true)
    setError('')
    setSelected(null)
    api
      .get<StudentNoticeFeed>('/notices/student/feed', {
        params: {
          ...(month ? { month } : {}),
          ...(query ? { q: query } : {}),
          page,
          page_size: PAGE_SIZE,
        },
      })
      .then((res) => {
        if (current) setFeed(res.data)
      })
      .catch((err) => {
        if (current) setError(errorMessage(err))
      })
      .finally(() => {
        if (current) setLoading(false)
      })
    return () => {
      current = false
    }
  }, [isStudent, institutionId, month, query, page, reloadCount])

  useEffect(() => setSearchInput(query), [query])

  useEffect(() => {
    if (feed && feed.page_count > 0 && page > feed.page_count) {
      const next = new URLSearchParams(searchParams)
      next.set('page', String(feed.page_count))
      setSearchParams(next, { replace: true })
    }
  }, [feed, page, searchParams, setSearchParams])

  const openDetail = useCallback(async (noticeId: number) => {
    const reqId = ++detailRequestSeq.current
    setSelected(null)
    setDetailError('')
    setDetailErrorId(null)
    setDetailLoadingId(noticeId)
    try {
      const res = await api.get<NoticeDetail>(`/notices/${noticeId}`)
      if (reqId === detailRequestSeq.current) {
        setSelected(res.data)
      }
    } catch (err) {
      if (reqId === detailRequestSeq.current) {
        setDetailError(errorMessage(err))
        setDetailErrorId(noticeId)
      }
    } finally {
      if (reqId === detailRequestSeq.current) {
        setDetailLoadingId(null)
      }
    }
  }, [])

  useEffect(() => {
    if (!isStudent || !noticeParam) return
    const noticeId = Number(noticeParam)
    if (Number.isInteger(noticeId) && noticeId > 0) void openDetail(noticeId)
  }, [isStudent, noticeParam, openDetail])

  if (user && user.role !== 'student') {
    if (user.role === 'admin') return <Navigate to="/admin/notices" replace />
    if (user.role === 'reviewer') return <Navigate to="/reviewer/queue" replace />
    if (user.role === 'issuer') return <Navigate to="/issuer/publish" replace />
  }

  const updateFilter = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams)
    if (value) next.set(key, value)
    else next.delete(key)
    next.delete('page')
    next.delete('notice')
    setSearchParams(next)
    setSelected(null)
  }

  const applySearch = (event: FormEvent) => {
    event.preventDefault()
    updateFilter('q', searchInput.trim())
  }

  const clearFilters = () => {
    setSearchInput('')
    setSearchParams({})
    setSelected(null)
  }

  const handleToggleFollow = useCallback(
    (noticeId: number) => {
      setFollowError('')
      void toggleFollow(noticeId).catch((err) => setFollowError(errorMessage(err)))
    },
    [toggleFollow],
  )

  const goToPage = (targetPage: number) => {
    const next = new URLSearchParams(searchParams)
    if (targetPage <= 1) next.delete('page')
    else next.set('page', String(targetPage))
    next.delete('notice')
    setSearchParams(next)
    setSelected(null)
  }

  const startIndex = feed && feed.total > 0 ? (page - 1) * PAGE_SIZE + 1 : 0
  const endIndex = feed ? Math.min(page * PAGE_SIZE, feed.total) : 0

  return (
    <div className="stack notice-feed-page">
      <section className="card notice-feed-header">
        <div>
          <p className="eyebrow">Your campus bulletin</p>
          <h1>{feed?.institution_name ? `Notices from ${feed.institution_name}` : 'My college notices'}</h1>
          <p className="muted">
            Official updates from your selected college.
          </p>
        </div>
        <Link className="button-link" to="/submit">Check a notice</Link>
      </section>

      {feed && (
        <section className="feed-stats" aria-label="Notice feed summary">
          <div className="feed-stat">
            <span>Official notices</span>
            <strong>{feed.total.toLocaleString()}</strong>
            <small>{month || query ? 'matching your filters' : 'in your college feed'}</small>
          </div>
          <div className="feed-stat">
            <span>Months available</span>
            <strong>{feed.months.length.toLocaleString()}</strong>
            <small>with a publication date</small>
          </div>
          <div className="feed-stat">
            <span>Date unavailable</span>
            <strong>{feed.undated_count.toLocaleString()}</strong>
            <small>without a published date</small>
          </div>
        </section>
      )}

      <section className="card notice-browser">
        <div className="notice-browser-head">
          <div>
            <p className="eyebrow">The official record</p>
            <h2>Browse notices</h2>
          </div>
          <span className="notice-order-note">{feed?.board_first ? 'Student Notices in official board order, then other updates by date' : 'Newest publication dates first'}</span>
        </div>

        <div className="notice-filters">
          <form className="notice-search" onSubmit={applySearch} role="search">
            <label htmlFor="notice-search-input">Search notices</label>
            <div className="search-control">
              <input
                id="notice-search-input"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Title, issuer or notice text"
              />
              <button type="submit">Search</button>
            </div>
          </form>
          <label className="month-filter">
            Publication month
            <select value={month} onChange={(event) => updateFilter('month', event.target.value)}>
              <option value="">All months</option>
              {feed?.months.map((entry) => (
                <option key={entry.month} value={entry.month}>
                  {formatMonth(entry.month)} · {entry.count}
                </option>
              ))}
              {Boolean(feed?.undated_count) && (
                <option value="undated">Date unavailable · {feed?.undated_count}</option>
              )}
            </select>
          </label>
          {(month || query) && (
            <button type="button" className="btn-secondary clear-filter" onClick={clearFilters}>
              Clear filters
            </button>
          )}
        </div>

        {loading ? (
          <div className="notice-loading" role="status">Loading your college notices…</div>
        ) : error ? (
          <div className="feed-empty" role="alert">
            <strong>We couldn’t load the notice feed.</strong>
            <p>{error}</p>
            <button type="button" className="btn-secondary" onClick={() => setReloadCount((c) => c + 1)}>
              Try again
            </button>
          </div>
        ) : feed?.items.length ? (
          <>
            {selected && !feed.items.some((item) => item.id === selected.id) && (
              <NoticeDetailCard
                detail={selected}
                isStudent={isStudent}
                following={noticeIds.has(selected.id)}
                followBusy={busyIds.has(selected.id)}
                onToggleFollow={handleToggleFollow}
                onClose={() => setSelected(null)}
              />
            )}
            {detailLoadingId !== null && !feed.items.some((item) => item.id === detailLoadingId) && (
              <section className="card notice-detail-card" role="status" aria-live="polite">
                Loading notice details…
              </section>
            )}
            {detailErrorId !== null && !feed.items.some((item) => item.id === detailErrorId) && detailError && (
              <p className="error notice-detail-error" role="alert">{detailError}</p>
            )}
            <div className="notice-list">
              {feed.items.map((notice) => (
                <article className="notice-item" key={notice.id}>
                  <div className={`notice-date-tile${notice.published_on ? '' : ' notice-date-undated'}`}>
                    {notice.published_on ? (
                      <>
                        <strong>
                          {new Intl.DateTimeFormat('en-IN', {
                            day: '2-digit',
                            timeZone: 'UTC',
                          }).format(new Date(`${notice.published_on}T00:00:00Z`))}
                        </strong>
                        <span>
                          {new Intl.DateTimeFormat('en-IN', {
                            month: 'short',
                            timeZone: 'UTC',
                          }).format(new Date(`${notice.published_on}T00:00:00Z`))}
                        </span>
                      </>
                    ) : (
                      <span>Undated</span>
                    )}
                  </div>
                  <div className="notice-item-content">
                    <div className="notice-item-meta">
                      <span>{notice.issuer || feed.institution_name}</span>
                      {notice.audience && <span>{notice.audience}</span>}
                      <span>{formatPublishedDate(notice)}</span>
                    </div>
                    <h3>{notice.title || 'Official institutional notice'}</h3>
                    {notice.preview && <p>{notice.preview}</p>}
                    <div className="notice-item-footer">
                      <span className="notice-source-label">Official source</span>
                      {user?.role === 'student' && <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyIds.has(notice.id)}
                        onClick={() => {
                          setFollowError('')
                          void toggleFollow(notice.id).catch((err) => setFollowError(errorMessage(err)))
                        }}
                      >
                        {busyIds.has(notice.id) ? 'Saving…' : noticeIds.has(notice.id) ? 'Following' : 'Follow notice'}
                      </button>}
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={detailLoadingId !== null}
                        onClick={() => {
                          if (selected?.id === notice.id) setSelected(null)
                          else void openDetail(notice.id)
                        }}
                      >
                        {detailLoadingId === notice.id
                          ? 'Loading…'
                          : selected?.id === notice.id
                            ? 'Hide notice'
                            : 'View notice'}
                      </button>
                    </div>
                  </div>
                  {detailLoadingId === notice.id && (
                    <section className="card notice-detail-card" role="status" aria-live="polite">
                      Loading notice details…
                    </section>
                  )}
                  {detailErrorId === notice.id && detailError && (
                    <p className="error notice-detail-error" role="alert">{detailError}</p>
                  )}
                  {selected?.id === notice.id && (
                    <NoticeDetailCard
                      detail={selected}
                      isStudent={isStudent}
                      following={noticeIds.has(selected.id)}
                      followBusy={busyIds.has(selected.id)}
                      onToggleFollow={handleToggleFollow}
                    />
                  )}
                </article>
              ))}
            </div>
            <div className="feed-pagination" aria-label="Notice feed pagination">
              <span>Showing {startIndex}–{endIndex} of {feed.total.toLocaleString()}</span>
              <div>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={page <= 1}
                  onClick={() => goToPage(page - 1)}
                >
                  Previous
                </button>
                <span>Page {page} of {feed.page_count}</span>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={page >= feed.page_count}
                  onClick={() => goToPage(page + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        ) : (
          <div className="feed-empty">
            <span className="empty-mark" aria-hidden="true">—</span>
            <strong>
              {query
                ? 'No notices match that search.'
                : month === 'undated'
                  ? 'No undated notices in this feed.'
                  : month
                    ? `No notices published in ${formatMonth(month)}.`
                    : 'No official notices are available for this college yet.'}
            </strong>
            <p>
              {query || month
                ? 'Try another month or clear your filters to see more notices.'
                : 'When new official notices are collected, they will appear here.'}
            </p>
            {(query || month) && (
              <button type="button" className="btn-secondary" onClick={clearFilters}>
                Show all notices
              </button>
            )}
          </div>
        )}
        {followError && <p className="error" role="alert">{followError}</p>}
      </section>

    </div>
  )
}
