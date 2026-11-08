import { useCallback, useEffect, useRef, useState } from 'react'

// Record a short spoken question from the HR observer's own microphone (a
// separate capture: the observer never publishes into the room for this).
// stop() resolves with the recorded Blob (webm/opus). Auto-stops at maxMs.
export function useDictation({ maxMs = 60_000 } = {}) {
  const recRef = useRef(null)
  const chunksRef = useRef([])
  const streamRef = useRef(null)
  const timerRef = useRef(null)
  const resolveRef = useRef(null)
  const [recording, setRecording] = useState(false)
  const [error, setError] = useState('')

  const cleanup = useCallback(() => {
    clearTimeout(timerRef.current)
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    recRef.current = null
    setRecording(false)
  }, [])

  const stop = useCallback(() => new Promise((resolve) => {
    const rec = recRef.current
    if (!rec || rec.state === 'inactive') {
      resolve(null)
      return
    }
    resolveRef.current = resolve
    rec.stop()
  }), [])

  const start = useCallback(async () => {
    setError('')
    if (recRef.current) return
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      const mime = window.MediaRecorder?.isTypeSupported?.('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : ''
      const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined)
      chunksRef.current = []
      rec.ondataavailable = (e) => { if (e.data?.size) chunksRef.current.push(e.data) }
      rec.onstop = () => {
        const blob = chunksRef.current.length
          ? new Blob(chunksRef.current, { type: rec.mimeType || 'audio/webm' })
          : null
        cleanup()
        resolveRef.current?.(blob)
        resolveRef.current = null
      }
      recRef.current = rec
      rec.start()
      setRecording(true)
      timerRef.current = setTimeout(() => { if (rec.state !== 'inactive') rec.stop() }, maxMs)
    } catch {
      cleanup()
      setError('Microphone unavailable — allow it in the browser, or type the question.')
    }
  }, [cleanup, maxMs])

  useEffect(() => () => {
    if (recRef.current && recRef.current.state !== 'inactive') recRef.current.stop()
    cleanup()
  }, [cleanup])

  return { recording, error, start, stop }
}
