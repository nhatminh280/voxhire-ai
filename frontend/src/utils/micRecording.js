// Mic-only recording of one call participant (SOW-13 P6, §5.3): the upload
// fields of a part and the in-order chunk queue. Pure — no "@/" imports —
// so node:test covers it; hooks/useMicRecorder.js drives MediaRecorder.

export const CHUNK_UPLOAD_MS = 30_000
// A keepalive request (the upload on page hide) may carry about 64 KB.
export const KEEPALIVE_MAX_BYTES = 60_000

const AUDIO_TYPES = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/webm', 'audio/mp4']

// The first audio container the browser can record ('' = its default).
export function pickAudioMime(isTypeSupported) {
  if (typeof isTypeSupported !== 'function') return ''
  return AUDIO_TYPES.find((type) => isTypeSupported(type)) ?? ''
}

// The §5.3 form fields of one upload of a part (times in epoch seconds on
// the browser clock; the server corrects them by client_now).
export function recordingFields({ recordingId, speaker, displayName, identity, startedAt, now = Date.now() / 1000 }) {
  const fields = {
    recording_id: recordingId,
    kind: 'audio',
    speaker,
    started_at: String(startedAt),
    client_now: String(now),
  }
  if (displayName) fields.display_name = displayName
  if (identity) fields.identity = identity
  return fields
}

// The chunks of ONE recording go out one at a time and in order (the server
// appends them into one file). A chunk that fails stays queued and goes out
// with the next one, so the stored file never has a hole. finish() sends
// what is left as the final upload — skipped when nothing was recorded.
// Nothing here ever rejects: a failure is reported to onError.
export function createChunkQueue({ sendChunk, sendFinal, toBlob, onError = () => {} }) {
  let parts = []
  let sent = false
  let finished = false
  let chain = Promise.resolve()
  const run = (job) => {
    chain = chain.then(job).then(() => undefined, (err) => { onError(err) })
    return chain
  }
  return {
    add(part) {
      if (!finished && part && part.size !== 0) parts.push(part)
    },
    // Upload what has been recorded so far (taken when the upload starts).
    flush() {
      return run(async () => {
        if (!parts.length) return
        const batch = parts
        parts = []
        try {
          await sendChunk(toBlob(batch))
          sent = true
        } catch (err) {
          parts = [...batch, ...parts]
          onError(err)
        }
      })
    },
    finish(options) {
      if (finished) return chain
      finished = true
      return run(async () => {
        const batch = parts
        parts = []
        if (!batch.length && !sent) return
        await sendFinal(toBlob(batch), options)
      })
    },
    get pending() {
      return parts.length
    },
  }
}
