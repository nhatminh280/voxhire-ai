// Small media helpers shared by the lobby and the rooms.
import { useEffect, useState } from 'react'

export const isPhone = () =>
  /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent) ||
  (navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent) && window.innerWidth < 1100)

export const getCamMic = () => navigator.mediaDevices.getUserMedia({
  video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' },
  audio: { echoCancellation: true, noiseSuppression: true },
})

export const mediaErrorText = (e) => {
  if (e?.name === 'NotAllowedError') return 'Camera or microphone access was blocked. Allow it in the address bar (the camera icon) and try again.'
  if (e?.name === 'NotFoundError') return 'No camera or microphone was found. Connect one and try again.'
  if (e?.name === 'NotReadableError') return 'The camera or microphone is used by another app. Close it and try again.'
  return e?.message || String(e)
}

/** 0..1 input level of the stream's audio track (≈15 updates / s). */
export function useMicLevel(stream) {
  const [level, setLevel] = useState(0)
  useEffect(() => {
    if (!stream?.getAudioTracks().length) return
    const Ctx = window.AudioContext || window.webkitAudioContext
    const ctx = new Ctx()
    const src = ctx.createMediaStreamSource(stream)
    const an = ctx.createAnalyser()
    an.fftSize = 512
    src.connect(an)
    const buf = new Uint8Array(an.fftSize)
    const id = setInterval(() => {
      an.getByteTimeDomainData(buf)
      let peak = 0
      for (const v of buf) peak = Math.max(peak, Math.abs(v - 128))
      setLevel(Math.min(1, peak / 64))
    }, 66)
    return () => { clearInterval(id); src.disconnect(); ctx.close().catch(() => {}) }
  }, [stream])
  return level
}

export const newId = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`)
export const speechLang = (lang) => (lang === 'vi' ? 'vi-VN' : 'en-US')
