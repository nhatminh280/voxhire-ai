import { useCallback, useEffect, useRef, useState } from 'react'

const PREVIEW = {
  video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 24 } },
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
}

// The camera + microphone of a call lobby (the device check). The stream
// stays open until stop() or unmount; the interviewer joins the call with
// it, the candidate hands over to the session recorder instead.
export function useMediaPreview() {
  const streamRef = useRef(null)
  const [stream, setStream] = useState(null)
  const [error, setError] = useState('')

  const stop = useCallback(() => {
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    setStream(null)
  }, [])

  const start = useCallback(async () => {
    let media = null
    let failure = ''
    try {
      media = await navigator.mediaDevices.getUserMedia(PREVIEW)
    } catch (err) {
      failure = err?.name === 'NotAllowedError'
        ? 'Camera and microphone access was blocked. Allow it in the browser bar, then try again.'
        : `Camera or microphone unavailable: ${err?.message || err}`
    }
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = media
    setStream(media)
    setError(failure)
    return media
  }, [])

  useEffect(() => () => {
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
  }, [])

  return { stream, error, start, stop }
}

// 0…1: how loud the stream's microphone is right now (the lobby's meter).
export function useMicLevel(stream) {
  const [level, setLevel] = useState(0)

  useEffect(() => {
    const track = stream?.getAudioTracks?.()[0]
    const AudioCtx = window.AudioContext || window.webkitAudioContext
    if (!track || !AudioCtx) return undefined
    const ctx = new AudioCtx()
    const source = ctx.createMediaStreamSource(new MediaStream([track]))
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 512
    source.connect(analyser)
    const data = new Uint8Array(analyser.fftSize)
    let frame = 0
    let last = 0
    const tick = (now) => {
      if (now - last > 100) {
        last = now
        analyser.getByteTimeDomainData(data)
        let peak = 0
        for (const v of data) peak = Math.max(peak, Math.abs(v - 128))
        setLevel(Math.min(1, peak / 64))
      }
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => {
      cancelAnimationFrame(frame)
      source.disconnect()
      ctx.close().catch(() => {})
    }
  }, [stream])

  return stream ? level : 0
}
