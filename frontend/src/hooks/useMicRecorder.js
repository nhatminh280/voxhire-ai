import { useCallback, useEffect, useRef, useState } from 'react'
import { uploadAudioPart } from '@/api/live.js'
import {
  CHUNK_UPLOAD_MS,
  KEEPALIVE_MAX_BYTES,
  createChunkQueue,
  pickAudioMime,
  recordingFields,
} from '@/utils/micRecording.js'

const AUDIO_BITRATE = 32_000
const TIMESLICE_MS = 1000

// Records ONE participant's microphone on its own (SOW-13 P6) for the
// speaker-labelled transcript built after a human-led call: audio only
// (opus ~32 kbps), a new part (recording_id) every time it starts, a chunk
// upload every 30 s and a final upload on stop / unmount / page hide —
// through the same routes as the camera recorder, with the §5.3 fields
// (recording_id, kind=audio, speaker, display_name, identity, started_at,
// client_now).
//
// track:      the mic MediaStreamTrack to record (null = not recording).
//             Pass the track the call publishes: a muted mic records silence.
// getHeaders: () => the caller's credentials (candidate lease or
//             interviewer link), read at every upload.
// stop():     ends the current part; resolves once its end is uploaded.
export function useMicRecorder({ sessionId, track, speaker, displayName, identity, getHeaders }) {
  const [recording, setRecording] = useState(false)
  const stopRef = useRef(null)
  const metaRef = useRef({ speaker, displayName, identity, getHeaders })

  useEffect(() => {
    metaRef.current = { speaker, displayName, identity, getHeaders }
  }, [speaker, displayName, identity, getHeaders])

  useEffect(() => {
    if (!sessionId || !track || track.readyState === 'ended') return undefined
    if (typeof window.MediaRecorder === 'undefined') return undefined
    const mime = pickAudioMime(window.MediaRecorder.isTypeSupported?.bind(window.MediaRecorder))
    let recorder
    try {
      recorder = new window.MediaRecorder(new MediaStream([track]), {
        ...(mime ? { mimeType: mime } : {}),
        audioBitsPerSecond: AUDIO_BITRATE,
      })
    } catch (err) {
      console.warn('[mic-recorder] the microphone cannot be recorded:', err)
      return undefined
    }

    const recordingId = crypto.randomUUID()
    const startedAt = Date.now() / 1000
    const type = recorder.mimeType || mime || 'audio/webm'
    const upload = (final) => (blob, options = {}) => {
      const meta = metaRef.current
      return uploadAudioPart(
        sessionId,
        blob,
        recordingFields({
          recordingId,
          startedAt,
          speaker: meta.speaker,
          displayName: meta.displayName,
          identity: meta.identity,
        }),
        {
          headers: meta.getHeaders?.() ?? {},
          final,
          keepalive: Boolean(options.keepalive) && blob.size <= KEEPALIVE_MAX_BYTES,
        },
      )
    }
    const queue = createChunkQueue({
      sendChunk: upload(false),
      sendFinal: upload(true),
      toBlob: (parts) => new Blob(parts, { type }),
      onError: (err) => console.warn('[mic-recorder] upload failed:', err),
    })
    recorder.ondataavailable = (event) => queue.add(event.data)
    recorder.onstart = () => setRecording(true)
    const timer = setInterval(() => queue.flush(), CHUNK_UPLOAD_MS)

    let done = null
    const stop = ({ unloading = false } = {}) => {
      if (done) return done
      clearInterval(timer)
      if (unloading) {
        // The page is going away: what was recorded goes out now, with
        // keepalive; the recorder's last second is lost.
        done = queue.finish({ keepalive: true })
        try { recorder.stop() } catch { /* already stopped */ }
        return done
      }
      done = new Promise((resolve) => {
        if (recorder.state === 'inactive') {
          resolve()
          return
        }
        recorder.onstop = () => resolve()
        try {
          recorder.stop()
        } catch {
          resolve()
        }
      }).then(() => {
        setRecording(false)
        return queue.finish()
      })
      return done
    }
    const onPageHide = () => stop({ unloading: true })
    window.addEventListener('pagehide', onPageHide)
    stopRef.current = stop
    try {
      recorder.start(TIMESLICE_MS)
    } catch (err) {
      console.warn('[mic-recorder] could not start:', err)
    }

    return () => {
      window.removeEventListener('pagehide', onPageHide)
      if (stopRef.current === stop) stopRef.current = null
      stop()
    }
  }, [sessionId, track])

  const stop = useCallback(() => stopRef.current?.() ?? Promise.resolve(), [])
  return { recording, stop }
}
