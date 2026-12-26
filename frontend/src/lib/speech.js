// Web Speech API wrapper (Chrome / Edge) + transcript poster for the call rooms.
import { useEffect, useRef } from 'react'
import { client } from './api.js'

const SR = typeof window !== 'undefined' ? (window.SpeechRecognition || window.webkitSpeechRecognition) : null
export const speechSupported = !!SR

/**
 * Continuous recogniser that restarts itself until stop() is called.
 * onFinal(text, startedAtMs) per finished utterance; onInterim(text) while speaking; onSpeech() on any result.
 */
export function createRecognizer({ lang = 'en-US', onInterim, onFinal, onSpeech, onError } = {}) {
  if (!SR) return null
  let rec = null
  let wanted = false
  let uttStart = null
  const boot = () => {
    rec = new SR()
    rec.lang = lang
    rec.continuous = true
    rec.interimResults = true
    rec.onresult = (e) => {
      let interim = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i]
        const text = r[0].transcript
        if (uttStart == null) uttStart = Date.now()
        onSpeech?.()
        if (r.isFinal) {
          if (text.trim()) onFinal?.(text.trim(), uttStart)
          uttStart = null
        } else interim += text
      }
      onInterim?.(interim)
    }
    rec.onerror = (e) => {
      if (e.error === 'not-allowed' || e.error === 'service-not-allowed') { wanted = false; onError?.(e.error) }
    }
    rec.onend = () => { onInterim?.(''); if (wanted) setTimeout(() => wanted && start(), 250) }
  }
  const start = () => {
    wanted = true
    try { if (!rec) boot(); rec.start() } catch { /* already started */ }
  }
  const stop = () => { wanted = false; uttStart = null; try { rec?.stop() } catch { /* not running */ } }
  return { start, stop, abort: () => { wanted = false; try { rec?.abort() } catch { /* ignore */ } } }
}

/** Posts every final utterance of this browser's mic to the server transcript. */
export function useTranscriptPoster({ sid, token, enabled, lang = 'en-US' }) {
  const ref = useRef(null)
  useEffect(() => {
    if (!enabled || !SR) return
    const api = client(token)
    const r = createRecognizer({
      lang,
      onFinal: (text, startedAt) => {
        api.post(`/room/${sid}/transcript`, { text, offset_s: startedAt ? (Date.now() - startedAt) / 1000 : 0 }).catch(() => {})
      },
    })
    ref.current = r
    r.start()
    return () => r.abort()
  }, [sid, token, enabled, lang])
  return speechSupported
}
