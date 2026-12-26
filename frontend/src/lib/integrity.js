// HR integrity view: how server-detected events and server checks are worded. Pure, unit-tested.
import { kindLabel } from './format.js'

// A confidence (0..1) as "N%"; '' when it is not a number.
export const pct = (c) => (typeof c === 'number' && Number.isFinite(c) ? `${Math.round(c * 100)}%` : '')

export const isServerEvent = (e) => e?.details?.source === 'server'
export const isStale = (e) => !!e?.details?.stale

// A browser event the server video check took back: the same rule as backend evaluator.server_rejected. Such a row is
// still listed (and HR can still review it) but is left out of the counted total, so the report shows it apart.
export function isServerRejected(e) {
  const d = e?.details
  if (!d || d.source === 'server') return false
  return (e.kind === 'multiple_faces' && !!d.server_static)
    || ((e.kind === 'gaze_away' || e.kind === 'multiple_faces') && d.server_check === 'not_seen')
}

// "Server: seen (confidence 92%)" on a browser event; '' when the server did not look at it (or it is a server event).
// "seen, likely a picture": the server saw two faces there, but the extra one was a still picture (a poster).
export function formatServerCheck(details, t) {
  if (!details || details.source === 'server' || !('server_check' in details)) return ''
  let word = { seen: 'seen', not_seen: 'not_seen' }[details.server_check] || 'not_checked'
  const c = word === 'not_checked' ? '' : pct(details.server_confidence)
  if (word === 'seen' && details.server_static) word = 'seenPicture'
  const words = t(`integrity.server.${word}`)
  return c ? t('integrity.serverCheckConfidence', { word: words, pct: c }) : t('integrity.serverCheck', { word: words })
}

// The kind pill's tone: by severity when counted; an uncounted, outdated (stale) or server-rejected row looks secondary.
export function pillTone(e) {
  if (!e?.counted || isStale(e) || isServerRejected(e)) return 'dim'
  return e.severity === 'high' ? 'danger' : e.severity === 'medium' ? 'human' : 'dim'
}

// Why an uncounted server row is only listed ('' when there is nothing more to say than "listed, not counted").
export function infoReason(e, t) {
  if (!e || e.counted) return ''
  if (e.details?.duplicate_of) return t('integrity.sameMoment')
  if (e.kind === 'gaze_away' && e.details?.reason === 'eyes') return t('integrity.eyesOnly')
  if (e.details?.provisional) return t('integrity.provisional')
  return ''
}

// Before printing: open every closed group (details elements) so the PDF shows their rows; returns the undo.
export function openForPrint(groups) {
  const closed = [...groups].filter((g) => !g.open)
  for (const g of closed) g.open = true
  return () => { for (const g of closed) g.open = false }
}

// The label HR reads for an event: a still face is a picture, not a second person.
export function eventLabel(e, t) {
  if (e.kind === 'multiple_faces' && e.details?.static) return t('integrity.stillFace')
  return kindLabel(e.kind, t)
}

// Counted events first-class, the rest go under "For information": `info` = listed, not counted (no review buttons);
// `rejected` = counted rows the server did not confirm (not in the header count; HR can still review them).
export function splitEvents(events) {
  const main = []
  const info = []
  const rejected = []
  for (const e of events || []) (!e.counted ? info : isServerRejected(e) ? rejected : main).push(e)
  return { main, info, rejected }
}

// Tokens of `integrity.not_checked` (and of a risk's coverage); '?' = a detection_unsupported event that did not name its detector.
export const NOT_CHECKED_TOKENS = ['server_video', 'server_audio', 'server_voice', 'server_voice_enrol', 'face', 'window_management', 'usb', '?']

// A token as plain words; an unknown token loses its underscores.
export const notCheckedLabel = (token, t) => (NOT_CHECKED_TOKENS.includes(token)
  ? t(`integrity.notChecked.${token === '?' ? 'unnamed' : token}`)
  : String(token).replace(/_/g, ' '))
export const notCheckedText = (tokens, t) => (tokens || []).map((x) => notCheckedLabel(x, t)).join(', ')

// ── the risk brain (#33/#34): a level for HR to look at, never a verdict ──
export const RISK_LEVELS = ['low', 'medium', 'high', 'insufficient']
export const riskLabel = (level, t) => (RISK_LEVELS.includes(level) ? t(`integrity.risk.${level}`) : String(level || '').replace(/_/g, ' '))
export const riskTone = (level) => ({ high: 'danger', medium: 'human', low: 'ok' })[level] || 'dim'

export const COVERAGE_TOKENS = ['face', 'focus', 'recording']
export const coverageLabel = (token, t) => (COVERAGE_TOKENS.includes(token) ? t(`integrity.coverage.${token}`) : notCheckedLabel(token, t))

// "Checked: face / gaze, tab switching · Not checked: recording" ('' when the brain sent no coverage).
export function coverageText(cov, t) {
  const part = (title, tokens) => (tokens?.length ? `${title}: ${tokens.map((x) => coverageLabel(x, t)).join(', ')}` : '')
  return [part(t('integrity.checked'), cov?.checked), part(t('integrity.notCheckedTitle'), cov?.not_checked)].filter(Boolean).join(' · ')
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
