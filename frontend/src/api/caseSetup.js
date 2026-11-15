// HR calls of the case setup screen and the final report (SOW-13 §5.1, §5.3,
// §5.5, §5.6 — the hr-ui slice's own wrappers). Every failure is an Error
// with .status and .detail (the server's text), so a page can tell a route
// another slice has not shipped yet (utils/caseSetup.js isUnavailable) from
// a real error.
import { apiFetch } from '@/api/client.js'
import { API } from '@/constants/api.js'
import { authHeaders } from '@/utils/auth.js'
import { bankItemsOfKind, detailText } from '@/utils/caseSetup.js'

// Sending a phase invite from the setup screen is HR's confirmation that
// they reviewed what the candidate meets: they built it there. The approve
// route wants all three items named (schemas/interview.py REVIEW_ITEMS).
const REVIEWED = ['questions', 'assignment', 'script']

async function failure(res, what) {
  let detail = null
  try {
    detail = (await res.json())?.detail ?? null
  } catch { /* not JSON */ }
  const err = new Error(detailText(detail) || `${what} failed (${res.status})`)
  err.status = res.status
  err.detail = typeof detail === 'string' ? detail : null
  return err
}

async function request(path, what, { method = 'GET', body } = {}) {
  const headers = { ...authHeaders() }
  const init = { method, headers }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(body)
  }
  const res = await apiFetch(`${API}${path}`, init)
  if (!res.ok) throw await failure(res, what)
  if (res.status === 204) return null
  const text = await res.text()
  return text ? JSON.parse(text) : null
}

// ── Case (§5.1, §5.6) ────────────────────────────────────────────────────────

// Creates / converts the three phase sessions; idempotent → [session × 3].
// One call per case at a time: React StrictMode runs the setup effect twice,
// and the second call would only wait on the server's row lock.
const phasesInFlight = new Map()
export function ensurePhases(caseId) {
  if (!phasesInFlight.has(caseId)) {
    const call = request(`/interviews/${caseId}/phases`, 'Preparing the phases', { method: 'POST' })
      .finally(() => phasesInFlight.delete(caseId))
    phasesInFlight.set(caseId, call)
  }
  return phasesInFlight.get(caseId)
}

// → {case, phases: [{phase, session, links, interviewers, report, hr, integrity, recordings}]}
export function getOverview(caseId) {
  return request(`/interviews/${caseId}/overview`, 'Loading the case')
}

// The case detail (plan included) — for the AI-suggested screening questions.
export function getCaseDetail(caseId) {
  return request(`/interviews/${caseId}`, 'Loading the case plan')
}

// body: {name?, email?, phone?}
export function updateCandidate(caseId, body) {
  return request(`/interviews/${caseId}/candidate`, 'Saving the candidate', { method: 'PUT', body })
}

// → {final_decision, final_note, decided_at}
export function saveFinalDecision(caseId, { decision, note }) {
  return request(`/interviews/${caseId}/decision`, 'Saving the decision', {
    method: 'PUT', body: { decision, note },
  })
}

// The AI summary over all phases (§5.5) → the case's rollup_report.
export function generateRollup(caseId) {
  return request(`/interviews/${caseId}/rollup`, 'Generating the AI summary', { method: 'POST' })
}

// ── One phase session ────────────────────────────────────────────────────────

export function listInterviewers(sessionId) {
  return request(`/sessions/${sessionId}/interviewers`, 'Loading the interviewers')
}

// → the whole list; the invite mails go out at once when the phase is
// scheduled, else when it is approved.
export function addInterviewers(sessionId, emails) {
  return request(`/sessions/${sessionId}/interviewers`, 'Adding the interviewers', {
    method: 'POST', body: { emails },
  })
}

export function removeInterviewer(sessionId, participantId) {
  return request(`/sessions/${sessionId}/interviewers/${participantId}`, 'Removing the interviewer', {
    method: 'DELETE',
  })
}

// → {candidate_url, interviewer_url}
export function getLinks(sessionId) {
  return request(`/sessions/${sessionId}/links`, 'Loading the links')
}

// decision: 'pass' | 'fail' | 'hold' | null → {hr_evaluation, hr_decision, hr_evaluated_at}
export function saveEvaluation(sessionId, { text, decision }) {
  return request(`/sessions/${sessionId}/evaluation`, 'Saving the evaluation', {
    method: 'PUT', body: { text, decision },
  })
}

export function saveStructure(sessionId, structure) {
  return request(`/sessions/${sessionId}/structure`, 'Saving the phase content', {
    method: 'PUT', body: structure,
  })
}

// Screening only, before the phase is scheduled: 'ai_led' | 'human_led' →
// the session (409 once scheduled; 422 when the saved content cannot run in
// that mode).
export function setSessionMode(sessionId, mode) {
  return request(`/sessions/${sessionId}/mode`, 'Changing the interviewer', {
    method: 'PUT', body: { mode },
  })
}

// Mints the links and mails the invites. scheduledAt: ISO-8601 (409 when the
// slot is full).
export function approveSession(sessionId, scheduledAt) {
  return request(`/sessions/${sessionId}/approve`, 'Sending the invite', {
    method: 'POST', body: { reviewed: REVIEWED, scheduled_at: scheduledAt },
  })
}

// A new start time (in the future); the candidate gets a new invite mail.
export function rescheduleSession(sessionId, scheduledAt) {
  return request(`/sessions/${sessionId}/reschedule`, 'Changing the time', {
    method: 'POST', body: { scheduled_at: scheduledAt },
  })
}

export function cancelSession(sessionId, reason = null) {
  return request(`/sessions/${sessionId}/cancel`, 'Canceling the phase', {
    method: 'POST', body: { reason },
  })
}

// → the full report dict ({report: {score, summary, strengths, concerns, …}})
export function getSessionReport(sessionId) {
  return request(`/sessions/${sessionId}/report`, 'Loading the phase report')
}

// → {total, counts, unsupported, events: [{…, recording_id, seek_s, frames}]}
export function getIntegrity(sessionId) {
  return request(`/sessions/${sessionId}/integrity`, 'The integrity timeline')
}

// → [{id, kind, speaker, display_name, url, started_at, ended_at, duration_s, status}]
export function getRecordings(sessionId) {
  return request(`/sessions/${sessionId}/recordings`, 'The recordings')
}

// ── Banks ────────────────────────────────────────────────────────────────────

// kind: 'quiz' | 'dsa'. Filtered here too: the `kind` query is the oa
// slice's, an older backend ignores it and lists every problem.
export async function listProblems(kind) {
  const rows = await request(`/banks/problems?kind=${encodeURIComponent(kind)}`, 'Loading the problem bank')
  return bankItemsOfKind(rows, kind)
}

export function listQuestionSets() {
  return request('/banks/question-sets', 'Loading the question bank')
}

export function getQuestionSet(setId) {
  return request(`/banks/question-sets/${setId}`, 'Loading the question set')
}

// body: {name, type, language, questions: [{text, must_ask, skippable}]} → the
// new set (version 1, draft — a draft set resolves like an approved one).
export function createQuestionSet(body) {
  return request('/banks/question-sets', 'Saving the questions', { method: 'POST', body })
}
