// A case's sessions and the banks (SOW-01 §6, SOW-10 F3).
import { apiFetch } from '@/api/client.js'
import { API } from '@/constants/api.js'
import { authHeaders } from '@/utils/auth.js'

async function json(res, what) {
  if (res.ok) return res.json()
  let detail = `${what} failed (${res.status})`
  try {
    const body = await res.json()
    if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
  } catch { /* not JSON */ }
  throw new Error(detail)
}

const jsonHeaders = () => ({ 'Content-Type': 'application/json', ...authHeaders() })

export async function listSessions(caseId) {
  return json(await apiFetch(`${API}/interviews/${caseId}/sessions`, { headers: authHeaders() }), 'Loading sessions')
}

export async function getSession(sessionId) {
  return json(await apiFetch(`${API}/sessions/${sessionId}`, { headers: authHeaders() }), 'Loading the session')
}

export async function addSession(caseId, body) {
  return json(await apiFetch(`${API}/interviews/${caseId}/sessions`, {
    method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body),
  }), 'Adding the session')
}

export async function putStructure(sessionId, structure) {
  return json(await apiFetch(`${API}/sessions/${sessionId}/structure`, {
    method: 'PUT', headers: jsonHeaders(), body: JSON.stringify(structure),
  }), 'Saving the structure')
}

export async function approveSession(sessionId, { reviewed, scheduledAt = null }) {
  const body = { reviewed, ...(scheduledAt ? { scheduled_at: scheduledAt } : {}) }
  return json(await apiFetch(`${API}/sessions/${sessionId}/approve`, {
    method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body),
  }), 'Approving the session')
}

// kind: 'problems' | 'question-sets' | 'rubrics'
export async function listBank(kind, status = null) {
  const q = status ? `?status=${encodeURIComponent(status)}` : ''
  return json(await apiFetch(`${API}/banks/${kind}${q}`, { headers: authHeaders() }), `Loading ${kind}`)
}
