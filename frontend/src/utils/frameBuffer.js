// A short ring buffer of camera frames for integrity evidence (SOW-13 P7).
// A hidden <video> plays the camera track; every ~0.5 s a small JPEG
// (~320 px wide) is drawn from it and kept for ~12 s. When a look-away /
// extra face / phone event starts, evidence() waits until the frame at
// start + 3 s exists and picks the 7 frames of [start − 3 s, start + 3 s]
// (utils/frameSelect.js). Browser only; the selection logic is pure.

import { evidenceEnd, hasFramesUntil, selectFrames } from './frameSelect.js'

export const FRAME_DEFAULTS = { fps: 2, width: 320, quality: 0.6, keepMs: 12_000 }

// → { frames(), evidence(startedTs), stop() }, or null without a camera track.
export function createFrameBuffer(stream, options = {}) {
  const { fps, width, quality, keepMs } = { ...FRAME_DEFAULTS, ...options }
  const tracks = stream?.getVideoTracks?.() ?? []
  if (!tracks.length || typeof document === 'undefined') return null

  const video = document.createElement('video')
  video.muted = true
  video.playsInline = true
  video.srcObject = new MediaStream(tracks)
  video.style.display = 'none'
  document.body.appendChild(video)
  video.play().catch(() => { /* a muted offscreen video may autoplay; ignore */ })

  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d')
  let frames = []
  let stopped = false

  const capture = () => {
    if (stopped || !ctx || video.readyState < 2 || !video.videoWidth) return
    const w = Math.min(width, video.videoWidth)
    const h = Math.round((w * video.videoHeight) / video.videoWidth)
    if (canvas.width !== w) canvas.width = w
    if (canvas.height !== h) canvas.height = h
    try {
      ctx.drawImage(video, 0, 0, w, h)
    } catch {
      return
    }
    const t = Date.now()
    canvas.toBlob((blob) => {
      if (!blob || stopped) return
      frames.push({ t, blob })
      const oldest = Date.now() - keepMs
      frames = frames.filter((f) => f.t >= oldest)
    }, 'image/jpeg', quality)
  }
  const timer = setInterval(capture, Math.round(1000 / fps))

  const waitUntil = (t, timeoutMs) => new Promise((resolve) => {
    const deadline = Date.now() + timeoutMs
    const check = () => {
      if (stopped || hasFramesUntil(frames, t) || Date.now() >= deadline) resolve()
      else setTimeout(check, 250)
    }
    check()
  })

  return {
    frames: () => frames.slice(),
    // → [{ frame: { t, blob }, offsetMs }] for an event that started at
    // startedTs (Date.now() clock); waits (at most timeoutMs) for start + 3 s.
    async evidence(startedTs, { timeoutMs = 8000 } = {}) {
      await waitUntil(evidenceEnd(startedTs), timeoutMs)
      return selectFrames(frames, startedTs)
    },
    stop() {
      stopped = true
      clearInterval(timer)
      video.pause?.()
      video.srcObject = null
      video.remove()
    },
  }
}
