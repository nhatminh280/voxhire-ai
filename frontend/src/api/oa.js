// The OA test page's calls (SOW-13 §5.2). Every call carries the candidate
// link token, and writes the one-tab lease header (utils/candidateAuth.js).
// Errors carry `status` and the backend's `code` (e.g. oa_submitted,
// session_superseded, session_not_open).
import { apiFetch, newEventId } from '@/api/client.js'
import { API } from '@/constants/api.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'

const base = (sessionId) => `${API}/sessions/${sessionId}/oa`

async function json(res, what) {
  if (res.ok) return res.json()
  let detail = null
  try {
    detail = (await res.json())?.detail ?? null
  } catch { /* not JSON */ }
  const message = typeof detail === 'string' ? detail : detail?.message
  const err = new Error(message || `${what} failed (${res.status})`)
  err.status = res.status
  err.code = detail && typeof detail === 'object' ? detail.code ?? null : null
  err.detail = detail
  throw err
}

function send(sessionId, path, method, body, extra = {}) {
  return apiFetch(`${base(sessionId)}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', ...candidateHeaders(sessionId) },
    body: body === undefined ? undefined : JSON.stringify(body),
    ...extra,
  })
}

// → {state, status, server_now, deadline, minutes, counts, items, answers, code, result?}
export async function fetchOA(sessionId) {
  const res = await apiFetch(base(sessionId), { headers: candidateHeaders(sessionId) })
  return json(res, 'Loading the test')
}

// Idempotent on the server: a resend keeps the first deadline.
export async function startOA(sessionId) {
  return json(await send(sessionId, '/start', 'POST', undefined, { eventId: newEventId() }), 'Starting the test')
}

// `keepalive`: a last save while the page unloads (sent once, no retry).
const unloading = (keepalive) => (keepalive ? { keepalive: true, retry: false } : {})

export async function saveOAAnswers(sessionId, answers, { keepalive = false } = {}) {
  return json(await send(sessionId, '/answers', 'PUT', { answers }, unloading(keepalive)), 'Saving answers')
}

export async function saveOACode(sessionId, taskId, code, { keepalive = false } = {}) {
  return json(await send(sessionId, '/code', 'PUT', { task_id: taskId, code }, unloading(keepalive)), 'Saving code')
}

// The visible tests only → {test_results, tests_passed, tests_total, stdout, stderr, timed_out}
export async function runOATests(sessionId, taskId, code) {
  return json(await send(sessionId, '/run', 'POST', { task_id: taskId, code }), 'Running the tests')
}

// The last unsaved edits ride along; `auto` = the timer ran out.
export async function submitOA(sessionId, { answers = {}, code = {}, auto = false } = {}) {
  return json(await send(sessionId, '/submit', 'POST', { answers, code, auto }, { eventId: newEventId() }),
    'Submitting the test')
}
