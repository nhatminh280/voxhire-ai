import { API } from '@/constants/api.js'
import { STATUS_MAP } from '@/constants/result.js'
import { authHeaders, getToken } from '@/utils/auth.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'
import { toApiConfig } from '@/utils/interviewConfig.js'
import { toApiSections } from '@/utils/interviewStructure.js'

function formatSchedule(date) {
  const label = date.toLocaleString('en-US', {
    month: 'short',
    day: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
  return label.replace(',', ' ·')
}

// Format an ISO timestamp (or Date) for display ("Nov 03 · 2026 14:30").
export function fmtScheduled(value) {
  return formatSchedule(new Date(value))
}

function normalize(r) {
  const scheduledAt = r.scheduled_at ? new Date(r.scheduled_at) : null
  const score = r.report?.overall_score ?? null
  return {
    id: r.id,
    candidateName: r.candidate_name || 'Unknown',
    role: r.position || '—',
    seniority: '',
    scheduledAt,
    scheduledLabel: scheduledAt ? formatSchedule(scheduledAt) : '—',
    // Drafts have no link yet (and must not show one) — the fabricated
    // fallback would hit the DRAFT join guard with a 403.
    meetingLink: r.status === 'draft' ? null : r.meeting_url || `${window.location.origin}/interview/${r.id}`,
    status: STATUS_MAP[r.status] ?? r.status,
    // Raw backend status — the display label alone can't drive row behavior
    // (e.g. "send DRAFT rows to the review page, hide the link pill").
    rawStatus: r.status,
    score: score,
    maxScore: r.report?.max_score ?? 5,
    reportUrl: r.status === 'completed' ? `${API}/interviews/${r.id}/report` : null,
    rawReport: r.report || null,
    hasRecording: Boolean(r.has_recording),
  }
}

export async function fetchSlots(hoursAhead = 8, fromDate = null) {
  let url = `${API}/interviews/slots?hours_ahead=${hoursAhead}`
  if (fromDate) url += `&from_utc=${encodeURIComponent(fromDate.toISOString())}`
  const res = await fetch(url)
  if (!res.ok) throw new Error('Failed to load available slots')
  return res.json()
}

export async function loadInterviews() {
  const res = await fetch(`${API}/interviews`, { headers: authHeaders() })
  if (!res.ok) throw new Error('Failed to load interviews')
  const list = await res.json()
  return list.map(normalize)
}

// Build the multipart interview form shared by the instant alias and the
// draft flow (candidate, position, level, coding type, JD, requirements,
// language, CV, slot).
function interviewFormData(form) {
  const fd = new FormData()
  fd.append('candidate_name', form.candidateName.trim())
  if (form.email) fd.append('candidate_email', form.email.trim())
  fd.append('position', form.role.trim())
  fd.append('jd_text', form.jd.trim())
  if (form.requests?.trim()) fd.append('special_requirements', form.requests.trim())
  fd.append('interview_language', form.language || 'en')
  // B1: seniority drives how many problems the assignment has and how hard
  // (intern/junior: 2 DSA problems; mid/senior: 1). F7: an explicit coding
  // type overrides the AI-side rule; "auto" lets the rule decide.
  if (form.seniority) fd.append('level', form.seniority.toLowerCase())
  // Structure v2: the five parts HR switched on, plus the focus areas.
  if (form.structure) {
    const sections = toApiSections(form.structure)
    const test = sections.assignment
    // The coding type also rides the legacy field (the vi Orchestrator reads it).
    if (test.enabled && test.kind !== 'cognitive' && test.coding_mode !== 'auto') {
      fd.append('coding_mode', test.coding_mode)
    }
    const config = { sections }
    if (form.focusAreas?.length) config.focus_areas = form.focusAreas
    fd.append('config', JSON.stringify(config))
  } else {
    // Issue 4A checklist (older callers), only when HR changed something.
    const config = toApiConfig(form.config)
    if (config) fd.append('config', JSON.stringify(config))
  }
  if (form.cvFile) fd.append('cv_file', form.cvFile)
  if (form.scheduledAt) fd.append('scheduled_at', form.scheduledAt)
  return fd
}

export async function submitInterview(form) {
  const res = await fetch(`${API}/interviews/generate-link`, {
    method: 'POST',
    headers: authHeaders(),
    body: interviewFormData(form),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to create interview')
  }
  const data = await res.json()

  const scheduledAt = data.scheduled_at ? new Date(data.scheduled_at) : null
  return {
    id: data.interview_id,
    candidateName: data.candidate_name || form.candidateName.trim(),
    role: data.position || form.role.trim(),
    seniority: form.seniority || '',
    scheduledAt: data.scheduled_at || null,
    scheduledLabel: scheduledAt ? formatSchedule(scheduledAt) : '—',
    meetingLink: data.meeting_url || `${window.location.origin}/interview/${data.interview_id}`,
    status: 'Scheduled',
    score: null,
    maxScore: 5,
    reportUrl: null,
    rawReport: null,
  }
}

// Create a DRAFT interview (review-before-link). Planning + assignment run in
// a background task after the 201 — the review page polls fetchInterview()
// (and listens for the SSE plan_ready event), then refine → approve mints the
// link. Returns the raw DraftResponse { interview_id, status: 'draft', … }.
export async function createDraft(form) {
  const res = await fetch(`${API}/interviews/draft`, {
    method: 'POST',
    headers: authHeaders(),
    body: interviewFormData(form),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to create draft interview')
  }
  return res.json()
}

// Refine a draft's question set by chat. One bounded request; the response is
// { plan, error, restarted }: `plan` = the updated plan on success, the
// PREVIOUS plan plus a visible `error` on failure (never garbage, never 500),
// or `restarted` = true when the draft had lost its background planning and
// it was re-kicked (go back to waiting for the plan).
export async function refinePlan(interviewId, message) {
  const res = await fetch(`${API}/interviews/${interviewId}/plan/refine`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ message }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Refine request failed')
  }
  return res.json()
}

// HR's hand edit of a draft's question set (issue 4B): `body` is
// planEdit.toApiEdit's shape. Resolves to { interview_id, plan } (saved).
export async function editPlanQuestions(interviewId, body) {
  const res = await fetch(`${API}/interviews/${interviewId}/plan/questions`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    const detail = Array.isArray(err.detail)
      ? err.detail.map((d) => d.msg).join('; ')
      : err.detail
    throw new Error(detail || 'Failed to save the questions')
  }
  return res.json()
}

// Approve a draft: re-validates (and if needed re-picks) the slot, mints the
// room + meeting link, flips the row to SCHEDULED and sends the invite email.
// Optional `scheduledAt` (ISO string) overrides the slot held at draft time;
// omitted entirely, no body is sent (an empty JSON body would 422).
// `reviewed`: HR's confirmation ['questions', 'assignment', 'script'] — the
// backend refuses an approval that does not name all three.
export async function approveInterview(interviewId, scheduledAt = null, reviewed = []) {
  const body = { reviewed }
  if (scheduledAt) body.scheduled_at = scheduledAt
  const res = await fetch(`${API}/interviews/${interviewId}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to approve interview')
  }
  return res.json()
}

// HR hand edit of a draft (review before approval): the whole test, and the
// interview script (the three briefs). Draft only — 409 after approval.
async function _putDraft(url, body, fallback) {
  const res = await fetch(url, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    const detail = Array.isArray(err.detail)
      ? err.detail.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ')
      : err.detail
    throw new Error(detail || fallback)
  }
  return res.json()
}

export function editAssignment(interviewId, assignment) {
  return _putDraft(`${API}/interviews/${interviewId}/assignment`, assignment, 'Failed to save the test')
}

export function editPlanBriefs(interviewId, briefs) {
  return _putDraft(`${API}/interviews/${interviewId}/plan/briefs`, briefs, 'Failed to save the script')
}

// Regenerate the coding/cognitive assignment for an interview (D4: refine
// edits the plan only — this is the separate redesign action). HR-only
// (owner JWT). Optional `hints` = { track, codingMode, level } map to the
// backend's { track, coding_mode, level }; send no hints for a fresh roll.
export async function regenerateAssignment(interviewId, hints = {}) {
  const body = {}
  if (hints.track) body.track = hints.track
  if (hints.codingMode) body.coding_mode = hints.codingMode
  if (hints.level) body.level = hints.level
  const res = await fetch(`${API}/interviews/${interviewId}/generate-assignment`, {
    method: 'POST',
    ...(Object.keys(body).length
      ? {
          headers: { 'Content-Type': 'application/json', ...authHeaders() },
          body: JSON.stringify(body),
        }
      : { headers: authHeaders() }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to regenerate assignment')
  }
  return res.json()
}

export async function sendChat(interviewId, message) {
  const res = await fetch(`${API}/interviews/${interviewId}/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...candidateHeaders(interviewId) },
    body: JSON.stringify({ message }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Chat request failed')
  }
  return res.json()
}

// Report an anti-cheat signal (secondary monitor, tab switch, gaze-away) to the
// backend. Fire-and-forget: a failed report must never disrupt the interview.
// `event` is { kind, severity, detail?, ts }.
export async function reportProctorEvent(interviewId, event) {
  try {
    await fetch(`${API}/interviews/${interviewId}/proctor-event`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...candidateHeaders(interviewId) },
      body: JSON.stringify(event),
      keepalive: true,
    })
  } catch (e) {
    console.warn('[proctor] failed to report event:', e)
  }
}

export async function endInterview(interviewId) {
  const res = await fetch(`${API}/interviews/${interviewId}/end`, {
    method: 'POST',
    headers: candidateHeaders(interviewId),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to end interview')
  }
  return res.json()
}

// HR observer control (P12 tier 1): skip_question / mute_candidate /
// unmute_candidate / end. All control goes through this authenticated route —
// the observer's room token is subscribe-only and can publish nothing.
export async function hrControl(interviewId, action) {
  const res = await fetch(`${API}/interviews/${interviewId}/hr/control`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ action }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Control request failed')
  }
  return res.json()
}

// Speak as the interviewer (P12 tier 1.5): the backend relays the text into
// the room and the live worker speaks it in the agent's voice — the turn
// lands in the transcript through the normal voice pipeline.
export async function speakAsInterviewer(interviewId, message) {
  const res = await fetch(`${API}/interviews/${interviewId}/send-agent-message`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ message }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to speak as interviewer')
  }
  return res.json()
}

// HR live questions: dictate (speech-to-text in the session language) →
// polish (one question in the session language + duplicate check) → queue at
// the END of a part. The queue answers 409 with the reason when the part is
// over / on its last question.
async function _hrQuestionError(res, fallback) {
  const err = await res.json().catch(() => ({}))
  const detail = Array.isArray(err.detail)
    ? err.detail.map((d) => d.msg).join('; ')
    : err.detail
  return new Error(detail || fallback)
}

export async function transcribeHrQuestion(interviewId, blob) {
  const fd = new FormData()
  fd.append('file', blob, 'question.webm')
  const res = await fetch(`${API}/interviews/${interviewId}/hr/questions/transcribe`, {
    method: 'POST',
    headers: { ...authHeaders() },
    body: fd,
  })
  if (!res.ok) throw await _hrQuestionError(res, 'Speech-to-text failed — type the question instead')
  return res.json()
}

export async function polishHrQuestion(interviewId, body) {
  const res = await fetch(`${API}/interviews/${interviewId}/hr/questions/polish`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw await _hrQuestionError(res, 'Could not prepare the question')
  return res.json()
}

export async function queueHrQuestion(interviewId, body) {
  const res = await fetch(`${API}/interviews/${interviewId}/hr/questions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw await _hrQuestionError(res, 'Could not queue the question')
  return res.json()
}

// HR detail (plan, briefs, report, CV fields) — owner JWT only.
export async function fetchInterview(interviewId) {
  const res = await fetch(`${API}/interviews/${interviewId}`, { headers: authHeaders() })
  if (!res.ok) throw new Error('Interview not found')
  return res.json()
}

// What the candidate room may see (no plan text, report or CV; the MCQ key
// only after submission). Throws with .status so the room can tell an
// invalid/expired link (401/403) from a missing interview.
export async function fetchCandidateView(interviewId) {
  const res = await fetch(`${API}/interviews/${interviewId}/candidate-view`, {
    headers: candidateHeaders(interviewId),
  })
  if (!res.ok) {
    const err = new Error('Interview not found')
    err.status = res.status
    throw err
  }
  return res.json()
}

// Full persisted transcript (LiveTranscript backfill on join/reconnect).
// Returns { conversation_history: [{role, content, ts?, ...tags}] }.
// `headers` = whose credential: HR pages pass authHeaders() (the default),
// the candidate room passes candidateHeaders(id).
export async function fetchTranscript(interviewId, headers = authHeaders()) {
  const res = await fetch(`${API}/interviews/${interviewId}/transcript`, { headers })
  if (!res.ok) throw new Error('Transcript not available')
  return res.json()
}

// Upload one in-progress recording chunk. Fire-and-forget backup: if this fails,
// the final uploadRecording() call still captures everything still in memory.
export async function uploadChunk(interviewId, blob) {
  const fd = new FormData()
  fd.append('file', blob, 'chunk.webm')
  const res = await fetch(`${API}/interviews/${interviewId}/recording/chunk`, {
    method: 'POST',
    headers: candidateHeaders(interviewId),
    body: fd,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Chunk upload failed')
  }
  return res.json()
}

// Upload a recorded session blob (webm) for an interview. Streamed into MinIO
// by the backend.
export async function uploadRecording(interviewId, blob) {
  const fd = new FormData()
  fd.append('file', blob, 'recording.webm')
  const res = await fetch(`${API}/interviews/${interviewId}/recording`, {
    method: 'POST',
    headers: candidateHeaders(interviewId),
    body: fd,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Failed to upload recording')
  }
  return res.json()
}

// Download the evaluation report PDF. The endpoint requires auth, so a plain
// <a href> (which can't send the Bearer token) 401s — fetch it with the auth
// header, then trigger a browser download from the returned blob.
export async function downloadReportPdf(interviewId, candidateName) {
  const res = await fetch(`${API}/interviews/${interviewId}/report.pdf`, {
    headers: authHeaders(),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'PDF report not available')
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const safeName = (candidateName || interviewId).replace(/\s+/g, '_')
  const a = document.createElement('a')
  a.href = url
  a.download = `evaluation-${safeName}.pdf`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

// HR-facing candidate dossier (keyed by interview id). Returns CV, evaluation
// report, recording link, session info, and transcript.
export async function fetchCandidate(candidateId) {
  const res = await fetch(`${API}/candidate/${candidateId}`, { headers: authHeaders() })
  if (!res.ok) throw new Error('Candidate not found')
  return res.json()
}

// Silent-proctoring checkpoints (B14), ordered by start_s: the HR observer's
// first list and the post-interview review. HR owner JWT. Throws on any
// non-2xx (404 while the backend has no B14 route); callers treat that as an
// empty list.
export async function fetchProctorCheckpoints(interviewId) {
  const res = await fetch(`${API}/interviews/${interviewId}/proctor-checkpoints`, {
    headers: authHeaders(),
  })
  if (!res.ok) throw new Error('Proctor checkpoints not available')
  const data = await res.json()
  return Array.isArray(data) ? data : []
}

// Subscribe to SSE events for an interview (HR pages). Returns a cleanup
// function. EventSource cannot send headers, so the HR JWT rides in the query.
// `onEvent` receives the parsed event object (e.g. { event: 'report_ready' }).
export function subscribeToEvents(interviewId, onEvent) {
  const token = getToken()
  const qs = token ? `?access_token=${encodeURIComponent(token)}` : ''
  const es = new EventSource(`${API}/interviews/${interviewId}/events${qs}`)
  es.onmessage = (e) => {
    try {
      const msg = JSON.parse(e.data)
      if (msg.event !== 'connected') onEvent(msg)
    } catch { /* ignore malformed SSE payloads */ }
  }
  es.onerror = () => es.close()
  return () => es.close()
}

// Ask the in-editor coding assistant. `messages` is the full chat history
// ([{ role: 'user' | 'assistant', content }]); `code` is the current editor
// contents attached as context. Returns { reply }.
export async function codeAssist(interviewId, messages, code) {
  const res = await fetch(`${API}/interviews/${interviewId}/code-assist`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...candidateHeaders(interviewId) },
    body: JSON.stringify({ messages, code, language: 'python' }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || 'Assistant request failed')
  }
  return res.json()
}
