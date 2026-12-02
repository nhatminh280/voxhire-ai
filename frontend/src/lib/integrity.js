// HR integrity view: how server-detected events and server checks are worded. Pure, unit-tested.
import { KIND_LABEL } from './format.js'

// A confidence (0..1) as "N%"; '' when it is not a number.
export const pct = (c) => (typeof c === 'number' && Number.isFinite(c) ? `${Math.round(c * 100)}%` : '')

export const isServerEvent = (e) => e?.details?.source === 'server'
export const isStale = (e) => !!e?.details?.stale

// "Server: seen (confidence 92%)" on a browser event; '' when the server did not look at it (or it is a server event).
// "seen, likely a picture": the server saw two faces there, but the extra one was a still picture (a poster).
export function formatServerCheck(details) {
  if (!details || details.source === 'server' || !('server_check' in details)) return ''
  let word = { seen: 'seen', not_seen: 'not seen' }[details.server_check] || 'not checked'
  const c = word === 'not checked' ? '' : pct(details.server_confidence)
  if (word === 'seen' && details.server_static) word = 'seen, likely a picture'
  return `Server: ${word}${c ? ` (confidence ${c})` : ''}`
}

// The kind pill's tone: by severity when counted; an uncounted or outdated (stale) row looks secondary.
export function pillTone(e) {
  if (!e?.counted || isStale(e)) return 'dim'
  return e.severity === 'high' ? 'danger' : e.severity === 'medium' ? 'human' : 'dim'
}

// Why an uncounted server row is only listed ('' when there is nothing more to say than "listed, not counted").
export function infoReason(e) {
  if (!e || e.counted) return ''
  if (e.details?.duplicate_of) return 'same moment as a browser event'
  if (e.details?.provisional) return 'provisional, not counted yet'
  return ''
}

// Before printing: open every closed group (details elements) so the PDF shows their rows; returns the undo.
export function openForPrint(groups) {
  const closed = [...groups].filter((g) => !g.open)
  for (const g of closed) g.open = true
  return () => { for (const g of closed) g.open = false }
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
  '?': 'a browser check',  // a detection_unsupported event that did not name its detector
}

// Tokens of `integrity.not_checked` as plain words; an unknown token loses its underscores.
export const notCheckedLabel = (token) => NOT_CHECKED_LABEL[token] || String(token).replace(/_/g, ' ')
export const notCheckedText = (tokens) => (tokens || []).map(notCheckedLabel).join(', ')

// ── the risk brain (#33/#34): a level for HR to look at, never a verdict ──
export const RISK_LABEL = { low: 'Low', medium: 'Medium', high: 'High', insufficient: 'Not enough data' }
export const riskLabel = (level) => RISK_LABEL[level] || String(level || '').replace(/_/g, ' ')
export const riskTone = (level) => ({ high: 'danger', medium: 'human', low: 'ok' })[level] || 'dim'

const COVERAGE_LABEL = { face: 'face / gaze', focus: 'tab switching', recording: 'recording' }
export const coverageLabel = (token) => COVERAGE_LABEL[token] || notCheckedLabel(token)

// "Checked: face / gaze, tab switching · Not checked: recording" ('' when the brain sent no coverage).
export function coverageText(cov) {
  const part = (title, tokens) => (tokens?.length ? `${title}: ${tokens.map(coverageLabel).join(', ')}` : '')
  return [part('Checked', cov?.checked), part('Not checked', cov?.not_checked)].filter(Boolean).join(' · ')
}

// A finding's pill tone follows its level.
export const findingTone = (f) => (f?.level === 'high' ? 'danger' : 'human')

// ── live HR alert (phases 1 and 3, docs/orchestrator/thiet-ke-canh-bao-hr.md) ──
// The browser tab's title while a running phase needs attention: "(!) " in front, once; the plain title otherwise.
const FLAG = '(!) '
export const flagTitle = (title, on) => {
  const plain = String(title || '').startsWith(FLAG) ? String(title).slice(FLAG.length) : String(title || '')
  return on ? FLAG + plain : plain
}

// The second-screen check (Window Management API) works in this browser: Chrome and Edge on a computer have
// `screen.isExtended`, Firefox and Safari do not. A proctored phase is not opened without it (rule of 01/12).
export const screenCheckable = (scr = globalThis.screen) => typeof scr?.isExtended === 'boolean'
