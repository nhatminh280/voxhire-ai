// One candidate session per interview at a time (backend lease, see
// backend/app/services/candidate_session.py). The page acquires the lease
// before joining, renews it every HEARTBEAT_MS, and releases it on page hide;
// a second tab / device is refused until the candidate takes over.

import { API } from '@/constants/api.js'
import {
  candidateHeaders,
  candidateSessionId,
  candidateToken,
  setCandidateSession,
} from '@/utils/candidateAuth.js'

export const HEARTBEAT_MS = 15_000

function newSessionId() {
  try {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID().replace(/-/g, '')
  } catch {
    // fall through
  }
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`
}

// The lease id of this page (created once per page load).
export function pageSessionId(interviewId) {
  let id = candidateSessionId(interviewId)
  if (!id) {
    id = newSessionId()
    setCandidateSession(interviewId, id)
  }
  return id
}

async function post(interviewId, path, body) {
  return fetch(`${API}/interviews/${interviewId}/candidate-session${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...candidateHeaders(interviewId) },
    body: JSON.stringify(body),
  })
}

async function detailCode(res) {
  const err = await res.json().catch(() => ({}))
  return err?.detail?.code || null
}

// → { ok: true } | { ok: false, code: 'session_active' | ..., message }
export async function acquireSession(interviewId, { takeover = false } = {}) {
  const session_id = pageSessionId(interviewId)
  const res = await post(interviewId, '', { session_id, takeover })
  if (res.ok) return { ok: true }
  return { ok: false, code: await detailCode(res) }
}

// true = still the holder; false = another tab took over; null = network blip
export async function renewSession(interviewId) {
  try {
    const res = await post(interviewId, '/heartbeat', { session_id: pageSessionId(interviewId) })
    if (res.ok) return true
    if (res.status === 409) return false
    return null
  } catch {
    return null
  }
}

// Page hide: free the lease at once so a reload re-acquires it (best effort).
export function releaseSession(interviewId) {
  const sessionId = candidateSessionId(interviewId)
  const token = candidateToken(interviewId)
  if (!sessionId || !token || !navigator.sendBeacon) return
  const url = `${API}/interviews/${interviewId}/candidate-session/release?ct=${encodeURIComponent(token)}`
  const body = new Blob([JSON.stringify({ session_id: sessionId })], { type: 'application/json' })
  try {
    navigator.sendBeacon(url, body)
  } catch {
    // the lease expires on its own
  }
}
