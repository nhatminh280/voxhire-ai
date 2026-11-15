// When this page's recorder started (browser clock, epoch seconds). Sent with
// every recording upload together with the browser's "now": the backend shifts
// it by the clock skew, so answer times (server clock) map onto the recording
// (task 3.15). Only the first start of a page counts.
const recordingStarts = new Map()

export function markRecordingStarted(interviewId, at = Date.now() / 1000) {
  if (!recordingStarts.has(interviewId)) recordingStarts.set(interviewId, at)
}

export function appendRecordingTiming(fd, interviewId, now = Date.now() / 1000) {
  const startedAt = recordingStarts.get(interviewId)
  if (startedAt == null) return
  fd.append('started_at', String(startedAt))
  fd.append('client_now', String(now))
}

// Recording parts (SOW-13 P6): every recorder start is its own part, named by
// a fresh recording id, with its own start time.
//   part = { recordingId, kind: 'video' | 'audio', speaker: 'candidate' |
//            'interviewer', startedAt (epoch s), displayName?, identity? }
export function newRecordingPart(kind = 'video', speaker = 'candidate', extra = {}) {
  return {
    recordingId: globalThis.crypto.randomUUID(),
    kind,
    speaker,
    startedAt: Date.now() / 1000,
    ...extra,
  }
}

// The upload fields of one chunk / final upload: a part's fields, or — for a
// caller without a part (older pages) — the single-file recording timing.
export function appendRecordingFields(fd, interviewId, part, now = Date.now() / 1000) {
  if (!part?.recordingId) {
    appendRecordingTiming(fd, interviewId, now)
    return
  }
  fd.append('recording_id', part.recordingId)
  fd.append('kind', part.kind || 'video')
  fd.append('speaker', part.speaker || 'candidate')
  if (part.displayName) fd.append('display_name', part.displayName)
  if (part.identity) fd.append('identity', part.identity)
  if (part.startedAt != null) {
    fd.append('started_at', String(part.startedAt))
    fd.append('client_now', String(now))
  }
}
