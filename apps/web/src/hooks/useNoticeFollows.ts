import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { StudentFollows } from '../api/types'

export function useNoticeFollows(enabled = true) {
  const [noticeIds, setNoticeIds] = useState<Set<number>>(new Set())
  const [busyIds, setBusyIds] = useState<Set<number>>(new Set())
  const noticeIdsRef = useRef<Set<number>>(noticeIds)
  noticeIdsRef.current = noticeIds
  const inFlightRef = useRef<Set<number>>(new Set())

  const refresh = useCallback(async () => {
    const response = await api.get<StudentFollows>('/alerts/follows')
    setNoticeIds(new Set(response.data.notices.map((entry) => entry.notice.id)))
  }, [])

  useEffect(() => {
    if (!enabled) {
      setNoticeIds(new Set())
      return
    }
    let cancelled = false
    api
      .get<StudentFollows>('/alerts/follows')
      .then((response) => {
        if (!cancelled) {
          setNoticeIds(new Set(response.data.notices.map((entry) => entry.notice.id)))
        }
      })
      .catch(() => {
        if (!cancelled) {
          setNoticeIds(new Set())
        }
      })
    return () => {
      cancelled = true
    }
  }, [enabled])

  const toggle = useCallback(async (noticeId: number) => {
    if (inFlightRef.current.has(noticeId)) return
    inFlightRef.current.add(noticeId)
    setBusyIds((current) => new Set(current).add(noticeId))
    const following = noticeIdsRef.current.has(noticeId)
    try {
      if (following) await api.delete(`/alerts/notices/${noticeId}/follow`)
      else await api.post(`/alerts/notices/${noticeId}/follow`)
      setNoticeIds((current) => {
        const next = new Set(current)
        if (following) next.delete(noticeId)
        else next.add(noticeId)
        return next
      })
      window.dispatchEvent(new CustomEvent('finalsay-alerts-updated'))
    } finally {
      inFlightRef.current.delete(noticeId)
      setBusyIds((current) => {
        const next = new Set(current)
        next.delete(noticeId)
        return next
      })
    }
  }, [])

  return { noticeIds, busyIds, toggle, refresh }
}
