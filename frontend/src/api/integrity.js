// Integrity evidence, timeline and recording parts (SOW-13 §5.3).
//   uploadFrames    candidate room: the frames around one event
//   fetchIntegrity  HR / interviewer: counts + timeline with jump offsets
//   fetchRecordings HR: the session's recording parts (presigned URLs)
import { apiFetch, newEventId } from '@/api/client.js'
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

// Attach evidence frames to an integrity event: `blobs` (≤ 8 JPEGs) with
// `offsets` = each frame's offset from the event start (ms). `headers` =
// the caller's credential (the candidate room passes candidateHeaders(id)).
// → { ok, event_id, frames: [{ key, offset_ms }] }
export async function uploadFrames(sessionId, eventId, blobs, offsets, headers = {}) {
  const fd = new FormData()
  blobs.forEach((blob, i) => fd.append('frames', blob, `${i}.jpg`))
  fd.append('offsets', JSON.stringify(offsets))
  const res = await apiFetch(`${API}/sessions/${sessionId}/integrity-events/${eventId}/frames`, {
    method: 'POST',
    headers,
    body: fd,
    // retried on a blip, applied once by the server (SOW-08)
    eventId: newEventId(),
  })
  return json(res, 'Uploading the frames')
}

// → { total, counts: { kind: n }, unsupported: [str], devices: str | null,
//     events: [{ id, kind, severity, detail, started_at, ended_at, duration_s,
//                recording_id, seek_s, frames: [{ key, url, offset_ms }] }] }
// `headers`: HR login by default; an interviewer page passes its own.
export async function fetchIntegrity(sessionId, headers = authHeaders()) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/integrity`, { headers })
  return json(res, 'Loading the integrity timeline')
}

// → [{ id, kind: video | audio, speaker: candidate | interviewer, identity,
//      display_name, key, url, started_at, ended_at, duration_s, status }]
// (HR only; `id` "legacy" = a session recorded by the older single-file recorder)
export async function fetchRecordings(sessionId) {
  const res = await apiFetch(`${API}/sessions/${sessionId}/recordings`, { headers: authHeaders() })
  return json(res, 'Loading the recordings')
}
