// HR integrity view: how server-detected events and server checks are worded. Pure, unit-tested.
import { KIND_LABEL } from './format.js'

// A confidence (0..1) as "N%"; '' when it is not a number.
export const pct = (c) => (typeof c === 'number' && Number.isFinite(c) ? `${Math.round(c * 100)}%` : '')

export const isServerEvent = (e) => e?.details?.source === 'server'
export const isStale = (e) => !!e?.details?.stale

// "Server: seen (confidence 92%)" on a browser event; '' when the server did not look at it (or it is a server event).
export function formatServerCheck(details) {
  if (!details || details.source === 'server' || !('server_check' in details)) return ''
  const word = { seen: 'seen', not_seen: 'not seen' }[details.server_check] || 'not checked'
  const c = word === 'not checked' ? '' : pct(details.server_confidence)
  return `Server: ${word}${c ? ` (confidence ${c})` : ''}`
}

// The label HR reads for an event: a still face is a picture, not a second person.
export function eventLabel(e) {
  if (e.kind === 'multiple_faces' && e.details?.static) return 'Still face (picture?)'
  return KIND_LABEL[e.kind] || e.kind
}

// Counted events first-class, the rest (listed, not counted) go under "For information".
export function splitEvents(events) {
  const main = []
  const info = []
  for (const e of events || []) (e.counted ? main : info).push(e)
  return { main, info }
}

const NOT_CHECKED_LABEL = {
  server_video: 'server video check',
  server_audio: 'server audio check',
  server_voice: 'other-voice check (off)',
  server_voice_enrol: 'other-voice check (no voice sample)',
  face: 'look-away check in the browser',
  window_management: 'second-screen check in the browser',
  usb: 'USB check in the browser',
}

// Tokens of `integrity.not_checked` as plain words; an unknown token loses its underscores.
export const notCheckedLabel = (token) => NOT_CHECKED_LABEL[token] || String(token).replace(/_/g, ' ')
export const notCheckedText = (tokens) => (tokens || []).map(notCheckedLabel).join(', ')
