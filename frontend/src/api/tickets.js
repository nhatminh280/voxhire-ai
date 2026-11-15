// Support tickets (SOW-05, task 5.4): the candidate reports, HR resolves.
import { apiFetch, newEventId } from '@/api/client.js'
import { API } from '@/constants/api.js'
import { authHeaders } from '@/utils/auth.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'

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

// The candidate room: one report (resent safely — the event id applies it once).
export async function raiseTicket(interviewId, { category, message = '', diagnostics = null }) {
  return json(await apiFetch(`${API}/interviews/${interviewId}/tickets`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...candidateHeaders(interviewId) },
    body: JSON.stringify({ category, message, diagnostics }),
    eventId: newEventId(),
  }), 'Sending the report')
}

// The candidate's "Tiếp tục" after a pause.
export async function continueSession(interviewId) {
  return json(await apiFetch(`${API}/interviews/${interviewId}/resume`, {
    method: 'POST', headers: candidateHeaders(interviewId), eventId: newEventId(),
  }), 'Continuing')
}

export async function listTicketInbox(status = 'unresolved') {
  return json(await apiFetch(`${API}/tickets?status=${encodeURIComponent(status)}`, {
    headers: authHeaders(),
  }), 'Loading tickets')
}

export async function updateTicket(ticketId, body) {
  return json(await apiFetch(`${API}/tickets/${ticketId}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  }), 'Updating the ticket')
}
