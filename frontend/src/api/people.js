// People calls of the HR pages (SOW-13 §5.1): the duplicate-candidate lookup
// of the create form and the candidate card. The setup screen keeps its own
// wrappers for the other §5.1 calls (api/caseSetup.js, hr-ui slice).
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
  const err = new Error(detail)
  err.status = res.status
  throw err
}

// Earlier cases of the person with this email or phone, company-wide:
// → {flagged, matches: [{interview_id, candidate_name, candidate_email,
//    candidate_phone, position, created_at, status, final_decision, mine,
//    integrity: {events, kinds}}]} (another HR user's case: name, email,
//    phone and decision are null). Send normalised values
//    (utils/candidateLookup.js lookupQuery); `exclude` leaves one case out.
export async function lookupCandidate({ email = null, phone = null, exclude = null } = {}) {
  const params = new URLSearchParams()
  if (email) params.set('email', email)
  if (phone) params.set('phone', phone)
  if (exclude) params.set('exclude', exclude)
  return json(await apiFetch(`${API}/candidates/lookup?${params}`, {
    headers: authHeaders(),
  }), 'Checking earlier interviews')
}

// {name?, email?, phone?} (an empty email / phone clears it) → the case card
// {id, candidate_name, candidate_email, candidate_phone, position, …}.
export async function updateCandidate(interviewId, fields) {
  return json(await apiFetch(`${API}/interviews/${interviewId}/candidate`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(fields),
  }), 'Saving the candidate')
}
