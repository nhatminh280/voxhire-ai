// Live updates for HR (SSE /api/events) — one stream for the one HR account.
import { useEffect, useRef } from 'react'
import { hrToken } from './api.js'

export function useHrEvents(onEvent, caseId) {
  const cb = useRef(onEvent)
  cb.current = onEvent
  useEffect(() => {
    const t = hrToken.get()
    if (!t) return undefined
    const es = new EventSource(`/api/events?token=${encodeURIComponent(t)}`)
    es.onmessage = (m) => {
      try {
        const e = JSON.parse(m.data)
        if (!caseId || e.case_id === caseId) cb.current(e)
      } catch { /* ignore */ }
    }
    return () => es.close()
  }, [caseId])
}
