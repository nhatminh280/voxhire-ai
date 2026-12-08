// Live updates for HR (SSE /api/events) — one stream for the one HR account.
// The stream opens with a short-lived ticket, never the login token (it would land in access logs).
import { useEffect, useRef } from 'react'
import { hr, hrToken } from './api.js'
import { reconnectDelay } from './sse.js'

export function useHrEvents(onEvent, caseId) {
  const cb = useRef(onEvent)
  cb.current = onEvent
  useEffect(() => {
    if (!hrToken.get()) return undefined
    let es = null
    let timer = null
    let attempt = 0
    let closed = false

    const retry = () => {
      if (closed) return
      timer = setTimeout(connect, reconnectDelay(attempt))
      attempt += 1
    }

    async function connect() {
      timer = null
      let ticket
      try {
        ticket = (await hr.post('/events/ticket')).ticket
      } catch {
        retry()
        return
      }
      if (closed) return
      es = new EventSource(`/api/events?ticket=${encodeURIComponent(ticket)}`)
      es.onopen = () => { attempt = 0 }
      es.onmessage = (m) => {
        try {
          const e = JSON.parse(m.data)
          if (!caseId || e.case_id === caseId) cb.current(e)
        } catch { /* ignore */ }
      }
      es.onerror = () => { // a ticket may have expired: close and fetch a fresh one
        es.close()
        es = null
        retry()
      }
    }

    connect()
    return () => {
      closed = true
      if (timer) clearTimeout(timer)
      if (es) es.close()
    }
  }, [caseId])
}
