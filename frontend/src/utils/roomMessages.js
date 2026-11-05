// Pure reducers for LiveKit room data messages (P11). Kept pure and React-free
// so the dispatch contract (`.local/docs/data-protocol.md`) is unit-testable:
// every consumer ignores unknown message types, and each known type maps to
// exactly one state transition here. Side-effectful branches (control:end
// finalizes the recording) stay in the component.

// The room transcript list keeps the newest TRANSCRIPT_CAP turns (P11 risk:
// interim flood + unbounded growth on long sessions).
export const TRANSCRIPT_CAP = 200

// ui:phase_changed event values (FROZEN in P10b — see data-protocol.md).
// ask/reprompted → the question in flight; answered/skipped resolve it;
// exhausted → all paced questions resolved.
export function initialPhaseProgress() {
  return {
    // Q n/total indicator (global across the paced question set).
    qNum: 0,
    qTotal: 0,
    currentPhaseId: null,
    // question_id → 'asked' | 'answered' | 'skipped'
    questionStates: {},
    finished: false,
  }
}

function _num(value) {
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

// One ui:phase_changed message → the next phase-progress state.
// Unknown event values leave the state untouched (ignore-unknown contract).
export function applyPhaseEvent(progress, msg) {
  if (!msg || msg.type !== 'ui:phase_changed') return progress
  const qTotal = _num(msg.question_total) ?? progress.qTotal
  const qNum = _num(msg.question_index) ?? progress.qNum
  const questionId = msg.question_id ?? null

  switch (msg.event) {
    case 'ask':
      if (!questionId) return progress
      return {
        ...progress,
        qNum,
        qTotal,
        currentPhaseId: msg.phase_id ?? progress.currentPhaseId,
        questionStates: { ...progress.questionStates, [questionId]: 'asked' },
        finished: false,
      }
    case 'reprompted':
      // Same question still in flight: numbers may repeat the ask, state stays
      // 'asked' (never regress an answered question).
      return { ...progress, qNum, qTotal }
    case 'answered':
    case 'skipped': {
      if (!questionId) return progress
      const questionStates = { ...progress.questionStates }
      // An answered/skipped event can only follow its own ask — but be
      // conservative: never overwrite 'answered' with 'skipped'.
      if (questionStates[questionId] !== 'answered') {
        questionStates[questionId] = msg.event
      }
      return { ...progress, qTotal, currentPhaseId: msg.phase_id ?? progress.currentPhaseId, questionStates }
    }
    case 'exhausted':
      // Fires after the last question resolved; nothing left to highlight.
      return { ...progress, finished: true }
    default:
      return progress
  }
}

// One ui:transcript message (final) → the next transcript list.
// Interim messages (final: false) are NOT stored here — the component keeps
// the latest one as a transient live-caption slot.
export function appendTranscriptTurn(entries, msg) {
  if (!msg || msg.type !== 'ui:transcript' || msg.final !== true) return entries
  // Trim + blank-skip to mirror the backend's persist rules (it skips
  // all-blank content): the live list and any backfill must normalize a
  // turn identically, or the role|ts|text dedupe key never matches.
  const text = String(msg.text ?? '').trim()
  if (!text) return entries
  const entry = {
    // 'hr' (P14 tier 2) passes through as its own role; anything else the
    // worker might send coerces to 'candidate' (version-skew safe).
    role: msg.role === 'agent' ? 'agent' : msg.role === 'hr' ? 'hr' : 'candidate',
    text,
    ts: _num(msg.ts),
  }
  if (msg.phase_id != null) entry.phaseId = msg.phase_id
  if (msg.question_id != null) entry.questionId = msg.question_id
  // Who issued a skip (P12, additive): 'engine' | 'hr' on skip turns.
  if (msg.by != null) entry.by = msg.by
  const next = [...entries, entry]
  return next.length > TRANSCRIPT_CAP ? next.slice(next.length - TRANSCRIPT_CAP) : next
}

function _turnKey(entry) {
  // The worker publishes ui:transcript and flushes the backend turn with the
  // SAME ts (the dedupe key across the live list and the backfill).
  return `${entry.role}|${entry.ts}|${entry.text}`
}

// Backfill (GET /{id}/transcript) + the live list → one deduped list.
// Backend turns: {role, content, ts?, phase_id?, question_id?, kind?}.
export function mergeBackfill(liveEntries, history) {
  const backfill = (Array.isArray(history) ? history : [])
    .map((turn) => {
      if (!turn || typeof turn !== 'object') return null
      const text = String(turn.content ?? '').trim()
      if (!text) return null
      const entry = {
        // Same coercion as appendTranscriptTurn: 'hr' is its own role (P14),
        // unknown roles coerce to 'candidate' so the dedupe key stays stable.
        role: turn.role === 'agent' ? 'agent' : turn.role === 'hr' ? 'hr' : 'candidate',
        text,
        ts: _num(turn.ts),
      }
      if (turn.phase_id != null) entry.phaseId = turn.phase_id
      if (turn.question_id != null) entry.questionId = turn.question_id
      // Who issued a skip (P12, additive): 'engine' | 'hr' on skip turns.
      if (turn.by != null) entry.by = turn.by
      return entry
    })
    .filter(Boolean)

  if (!backfill.length) {
    // Failed/empty backfill: keep the live list as-is (same reference — no
    // re-render, and the caller's "best-effort" contract holds).
    return liveEntries
  }
  // Dedupe in BOTH directions on role|ts|text: live entries already
  // persisted, and repeats inside the backfill itself — the worker's flush
  // is at-least-once (a timed-out POST can leave the same turn twice in the
  // backend history), so the merged list must be duplicate-free on its own.
  const seen = new Set()
  const merged = []
  for (const entry of backfill) {
    const key = _turnKey(entry)
    if (seen.has(key)) continue
    seen.add(key)
    merged.push(entry)
  }
  for (const entry of liveEntries) {
    const key = _turnKey(entry)
    if (seen.has(key)) continue
    seen.add(key)
    merged.push(entry)
  }
  return merged.length > TRANSCRIPT_CAP ? merged.slice(merged.length - TRANSCRIPT_CAP) : merged
}
