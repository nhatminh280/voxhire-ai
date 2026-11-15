// What the two pages of a human-led call (SOW-13 §5.4) do with room data
// messages and participants. Pure — node:test covers it.
//
// Data messages (reliable, JSON, default topic):
//   {type: "ui:mode", mode: "qa" | "coding"}           interviewer → room
//   {type: "ui:problem", problem: {id, title, statement} | null}
//   {type: "control:end"}                              server (backend) only
//   {type: "proctor:violation", kind, severity, ...}   server (backend) only

export const MODES = ['qa', 'coding']

export function isCandidate(identity) {
  return String(identity || '').startsWith('candidate-')
}

// A shown problem as the room carries it, or null when it is not one.
export function problemOf(value) {
  if (!value || typeof value !== 'object' || typeof value.id !== 'string' || !value.id) return null
  return {
    id: value.id,
    title: typeof value.title === 'string' ? value.title : '',
    statement: typeof value.statement === 'string' ? value.statement : '',
  }
}

// The command a data message carries for the candidate's screen, or null.
// `from` is the sending participant's identity; null = the server. Screen
// commands come from an interviewer (any participant but the candidate),
// the end only from the server: a candidate's browser can publish data
// too, and must not drive anyone's screen or end the call.
export function roomCommand(msg, from) {
  if (!msg || typeof msg !== 'object') return null
  if (msg.type === 'control:end') return from == null ? { end: true } : null
  if (msg.type === 'proctor:violation') return from == null ? { violation: msg } : null
  if (from == null || isCandidate(from)) return null
  if (msg.type === 'ui:mode' && MODES.includes(msg.mode)) return { mode: msg.mode }
  if (msg.type === 'ui:problem') {
    if (msg.problem === null) return { problem: null }
    const problem = problemOf(msg.problem)
    return problem ? { problem } : null
  }
  return null
}

const KIND_LABELS = {
  tab_switch: 'Left the page',
  gaze_away: 'Looked away',
  multiple_faces: 'Another face',
  phone_detected: 'Phone in view',
  secondary_monitor: 'Second screen',
  device_change: 'Device plugged in',
  key_shortcut: 'Key shortcut',
  detection_unsupported: 'Check unavailable',
}

export function kindLabel(kind) {
  return KIND_LABELS[kind] ?? String(kind || 'unknown').replace(/_/g, ' ')
}

export const initialFeed = { events: [], counts: {}, total: 0 }

// Shown in the feed but not counted (the report does not count them either,
// backend integrity_service.summary): a check the browser could not run, and
// the device list reported once when the candidate joined.
export function isCounted(msg) {
  if (msg?.kind === 'detection_unsupported') return false
  return !(msg?.kind === 'device_change' && /^initial\b/i.test(String(msg?.detail ?? '')))
}

// The feed's label of one event (the joining device list is not a plug-in).
export function eventLabel(event) {
  if (event?.kind === 'device_change' && !isCounted(event)) return 'Devices at start'
  return kindLabel(event?.kind)
}

// Epoch seconds from a time in seconds or milliseconds; `fallback` if none.
function epochSeconds(value, fallback) {
  const n = Number(value)
  if (value == null || !Number.isFinite(n) || n <= 0) return fallback
  return n > 1e11 ? n / 1000 : n
}

// The interviewer's live integrity feed: newest first (at most `keep`),
// counts per kind. `now` (epoch s) stands in when the message has no time.
export function applyViolation(feed, msg, now, keep = 50) {
  if (!msg?.kind) return feed
  const at = epochSeconds(msg.started_at ?? msg.ts, now)
  const event = {
    id: msg.event_id ?? msg.id ?? `${msg.kind}-${at}-${feed.total}`,
    kind: msg.kind,
    severity: msg.severity ?? 'medium',
    detail: msg.detail ?? '',
    at,
  }
  if (feed.events.some((e) => e.id === event.id)) return feed
  const events = [event, ...feed.events].slice(0, keep)
  if (!isCounted(event)) return { ...feed, events }
  return {
    events,
    counts: { ...feed.counts, [event.kind]: (feed.counts[event.kind] ?? 0) + 1 },
    total: feed.total + 1,
  }
}

// The feed so far, from GET /sessions/{sid}/integrity (§5.3) — what a
// reloaded interviewer page missed. Live messages add to it.
export function feedFromEvents(events, now) {
  return [...(events ?? [])]
    .filter((e) => e?.kind)
    .sort((a, b) => epochSeconds(a.started_at, 0) - epochSeconds(b.started_at, 0))
    .reduce((feed, e) => applyViolation(feed, e, now), initialFeed)
}

// The candidate's tile is the big one; everybody else is a small tile.
export function splitTiles(participants) {
  const candidate = participants.find((p) => isCandidate(p.identity)) ?? null
  return { candidate, others: participants.filter((p) => p !== candidate) }
}

// "14:05:09" for an epoch-seconds time (the viewer's clock and zone).
export function clockTime(epochSeconds) {
  const d = new Date(epochSeconds * 1000)
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':')
}
