// The human-led call (SOW-13 §5.4): the candidate's call token, the shared
// notepad, the interviewer's notes / bank picker / end, and the mic-only
// recording uploads (the §5.3 fields, through the camera recorder's routes).
import { apiFetch } from '@/api/client.js'
import { interviewerHeaders } from '@/api/interviewer.js'
import { API } from '@/constants/api.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'

async function json(res, what) {
  if (res.ok) return res.status === 204 ? null : res.json()
  let detail = null
  try {
    detail = (await res.json())?.detail ?? null
  } catch { /* not JSON */ }
  const message = typeof detail === 'string'
    ? detail
    : detail?.message ?? `${what} failed (${res.status})`
  const err = new Error(message)
  err.status = res.status
  err.detail = detail
  throw err
}

const jsonHeaders = (headers) => ({ 'Content-Type': 'application/json', ...headers })

// Candidate: the LiveKit token of the call → {url, token, identity}.
// Errors carry `status` + `detail` (403 session_not_open, 410 expired, 409 …).
export async function fetchCallToken(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/join-token?role=candidate`, {
    headers: candidateHeaders(sessionId),
  })
  const body = await json(res, 'Joining the call')
  return { url: body.livekit_url, token: body.token, identity: body.identity }
}

// → {text, mode: 'qa' | 'coding', problem: {id, title, statement} | null, updated_at}
export async function fetchNotepad(sessionId, headers) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/notepad`, { headers })
  return json(res, 'Loading the notepad')
}

export async function saveNotepad(sessionId, { text, mode, problem }) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/notepad`, {
    method: 'PUT',
    headers: jsonHeaders(interviewerHeaders(sessionId)),
    body: JSON.stringify({ text, mode, problem: problem ?? null }),
  })
  return json(res, 'Saving the notepad')
}

export async function fetchNotes(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/notes`, {
    headers: interviewerHeaders(sessionId),
  })
  return json(res, 'Loading your notes')
}

export async function saveNotes(sessionId, text) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/notes`, {
    method: 'PUT',
    headers: jsonHeaders(interviewerHeaders(sessionId)),
    body: JSON.stringify({ text }),
  })
  return json(res, 'Saving your notes')
}

// → [{id: "<uuid>@<version>", title, statement, starter_code, difficulty}]
export async function fetchBankProblems(sessionId, kind = 'dsa') {
  const res = await apiFetch(`${API}/sessions/${sessionId}/bank-problems?kind=${encodeURIComponent(kind)}`, {
    headers: interviewerHeaders(sessionId),
  })
  return json(res, 'Loading the problems')
}

// The session's integrity events so far (§5.3, the integrity slice's route):
// → {total, counts, unsupported, events: [{id, kind, severity, started_at, …}]}
export async function fetchIntegrity(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/integrity`, {
    headers: interviewerHeaders(sessionId),
  })
  return json(res, 'Loading the integrity events')
}

// The interviewer's "End interview": 409 when the call is no longer live.
export async function endCall(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/end`, {
    method: 'POST',
    headers: interviewerHeaders(sessionId),
  })
  return json(res, 'Ending the interview')
}

const EXTENSIONS = { 'audio/ogg': 'ogg', 'audio/mp4': 'm4a' }

// One upload of a mic-only part: a chunk (`final` false) or its end.
// `fields` = utils/micRecording.js recordingFields(); `headers` = the
// caller's credentials (candidateHeaders / interviewerHeaders).
export async function uploadAudioPart(sessionId, blob, fields, { headers, final = false, keepalive = false } = {}) {
  const fd = new FormData()
  const ext = EXTENSIONS[String(blob.type).split(';')[0]] ?? 'webm'
  fd.append('file', blob, `${fields.speaker || 'audio'}.${ext}`)
  for (const [key, value] of Object.entries(fields)) fd.append(key, value)
  const res = await apiFetch(`${API}/sessions/${sessionId}/${final ? 'recording' : 'recording/chunk'}`, {
    method: 'POST',
    headers,
    body: fd,
    keepalive,
    retry: false, // the chunk queue resends a failed chunk itself
  })
  return json(res, final ? 'Uploading the audio' : 'Uploading an audio chunk')
}
