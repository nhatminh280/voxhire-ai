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
