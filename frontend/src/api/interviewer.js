// Interviewer link pages (SOW-13 §5.1): what the interviewer sees before the
// call and the LiveKit join. Authenticated by the interviewer link token or,
// for a logged-in HR user, the login (utils/interviewerAuth.js).
import { apiFetch } from '@/api/client.js'
import { API } from '@/constants/api.js'
import { authHeaders } from '@/utils/auth.js'
import { interviewerToken, linkHeaders } from '@/utils/interviewerAuth.js'

// Credentials of an interviewer page: the link token, else the HR login.
export function interviewerHeaders(sessionId) {
  return linkHeaders(interviewerToken(sessionId)) ?? authHeaders()
}

async function json(res, what) {
  if (res.ok) return res.json()
  let detail = `${what} failed (${res.status})`
  try {
    const body = await res.json()
    if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
  } catch { /* not JSON */ }
  const err = new Error(detail)
  err.status = res.status
  throw err
}

// → {session: {id, type, mode, status, scheduled_at, language},
//    candidate: {name, position}, questions: [{id, text}]}
export async function fetchInterviewerView(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/interviewer-view`, {
    headers: interviewerHeaders(sessionId),
  })
  return json(res, 'Loading the session')
}

// → {token, url, room, identity, name} for LiveKit
export async function joinAsInterviewer(sessionId, name) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/interviewer-join`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...interviewerHeaders(sessionId) },
    body: JSON.stringify({ name }),
  })
  return json(res, 'Joining the session')
}
