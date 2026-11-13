// Pure reducers for LiveKit room data messages (P11). Kept pure and React-free
// so the dispatch contract (`.local/docs/data-protocol.md`) is unit-testable:
// every consumer ignores unknown message types, and each known type maps to
// exactly one state transition here. Side-effectful branches (control:end
// finalizes the recording) stay in the component.

// The room transcript list keeps the newest TRANSCRIPT_CAP turns (P11 risk:
// interim flood + unbounded growth on long sessions).
import { roomText } from './sessionLanguage.js'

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

// ── Multi-problem coding part (D2, issue #7: F4 / F5 / F6) ──────────────────
//
// The Orchestrator opens each problem with `ui:problem {index, total,
// deadline, problem, assistant_enabled, server_now}` (relayed by the
// backend's ui-command) — the ONLY way the candidate moves to the next
// problem. `null` state = a legacy single-problem session (no ui:problem
// ever): every panel behaves exactly as before.

const _WARN_PHASES = new Set(['coding', 'project'])

function _finite(v) {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

// Server-minus-client clock offset (seconds) from a server timestamp the
// message carries; 0 when absent (then the countdown trusts the local clock).
export function clockOffset(serverNow, clientNowMs = Date.now()) {
  const s = _finite(serverNow)
  return s === null ? 0 : s - clientNowMs / 1000
}

export function applyProblemEvent(state, msg) {
  if (msg?.type === 'ui:problem') {
    const index = msg.index
    if (!Number.isInteger(index) || index < 0) return state
    const same = state && state.index === index
    return {
      index,
      total: Number.isInteger(msg.total) && msg.total > 0 ? msg.total : (state?.total ?? index + 1),
      deadline: _finite(msg.deadline),
      offset: msg.server_now != null ? clockOffset(msg.server_now) : (state?.offset ?? 0),
      problem: msg.problem ?? (same ? state.problem : null),
      // A rejoin re-sends the same index: keep the warning + submit state.
      warn: same ? state.warn : false,
      submitted: state?.submitted ?? [],
    }
  }
  if (msg?.type === 'ui:timer_warning') {
    // FE only recolors the coding timer (F5) — other phases are not ours.
    if (!state || !_WARN_PHASES.has(msg.phase)) return state
    return state.warn ? state : { ...state, warn: true }
  }
  return state
}

// The candidate pressed "Nộp bài này" on `index` (B3c: only that problem locks).
export function markProblemSubmitted(state, index) {
  if (!state || state.submitted.includes(index)) return state
  return { ...state, submitted: [...state.submitted, index] }
}

// Rebuild the state from GET /interviews/{id} after a reload (F6 / B5):
// same problem, same server deadline, submitted problems read-only.
export function restoreProblemState(detail, clientNowMs = Date.now()) {
  const index = detail?.current_problem_index
  if (!Number.isInteger(index) || index < 0) return null
  const problems = detail?.assignment?.problems ?? []
  const results = detail?.assignment_result?.problems ?? []
  return {
    index,
    total: problems.length || index + 1,
    deadline: _finite(detail.problem_deadline),
    offset: clockOffset(detail.server_now, clientNowMs),
    problem: problems[index] ?? null,
    warn: false,
    submitted: results.flatMap((r, i) => (r ? [i] : [])),
  }
}

// Whole seconds left on the open problem, by the SERVER clock (F5: two
// machines with different system clocks show the same time left). null =
// no deadline; never negative.
export function secondsLeft(state, clientNowMs = Date.now()) {
  if (!state || state.deadline === null) return null
  const serverNow = clientNowMs / 1000 + (state.offset ?? 0)
  return Math.max(0, Math.round(state.deadline - serverNow))
}

// Candidate progress rail (issue: questions must not be public). The
// candidate view carries only a plan OUTLINE — phase titles + question ids —
// so the rail labels each question by its position ("Question 3" / "Câu 3")
// and still ticks it off from ui:phase_changed (keyed by question id).
export function phasesFromOutline(outline, language = 'en') {
  if (!Array.isArray(outline)) return []
  const word = String(language || '').toLowerCase().startsWith('vi') ? 'Câu' : 'Question'
  let n = 0
  return outline.map((phase) => ({
    id: phase.id,
    kind: phase.kind,
    title: phase.title,
    questions: (phase.question_ids || []).map((id) => {
      n += 1
      return { id, text: `${word} ${n}` }
    }),
  }))
}

// ui:proctor_count — silent proctoring (HR observer only; the candidate never
// receives it). The message carries `count` and the newest `kind`; the count
// the observer SHOWS is the number of distinct checkpoints it holds (see
// utils/proctorCheckpoints.js), since the message count only covers the
// current worker job. No `max` / `ending`: the AI never ends a session.
export function initialProctorCount() {
  return { count: 0, kind: null }
}

export function applyProctorCount(state, msg) {
  if (!msg || msg.type !== 'ui:proctor_count') return state
  const count = _num(msg.count)
  if (count === null || count < 0) return state
  return {
    count,
    kind: typeof msg.kind === 'string' && msg.kind ? msg.kind : state.kind,
  }
}

// ui:progress — Orchestrator sessions (vi): the parts of the session with
// their status and the question number. Never question text (the candidate
// receives it too).
const PART_KIND = { quiz: 'quiz', qa: 'qa', coding: 'coding', project: 'coding', closing: 'closing' }

export function applyProgress(state, msg) {
  if (!msg || msg.type !== 'ui:progress' || !Array.isArray(msg.parts)) return state
  return {
    phase: typeof msg.phase === 'string' ? msg.phase : null,
    parts: msg.parts
      .filter((p) => p && typeof p.phase === 'string')
      .map((p) => ({
        phase: p.phase,
        status: p.status === 'done' || p.status === 'current' ? p.status : 'upcoming',
        index: _num(p.index),
        total: Math.max(0, _num(p.total) ?? 0),
      })),
    accepts_hr_questions: msg.accepts_hr_questions === true,
  }
}

// PhaseSidebar view of ui:progress: one numbered row per question/problem,
// labelled in the session language; done parts read as answered, the current
// one up to its question number.
export function sidebarFromProgress(progress, language) {
  const t = roomText(language)
  const parts = progress?.parts || []
  const questionStates = {}
  const phases = parts.map((part) => {
    const kind = PART_KIND[part.phase] || part.phase
    const questions = Array.from({ length: part.total }, (_, i) => {
      const id = `${part.phase}-${i + 1}`
      if (part.status === 'done') questionStates[id] = 'answered'
      else if (part.status === 'current' && part.index) {
        if (i < part.index - 1) questionStates[id] = 'answered'
        else if (i === part.index - 1) questionStates[id] = 'asked'
      }
      return { id, text: `${t.question} ${i + 1}` }
    })
    return { id: part.phase, kind, title: t.kinds[kind] || part.phase, questions }
  })
  const current = parts.find((p) => p.status === 'current')
  return {
    phases,
    progress: {
      ...initialPhaseProgress(),
      currentPhaseId: current ? current.phase : null,
      questionStates,
      finished: parts.length > 0 && parts.every((p) => p.status === 'done'),
    },
  }
}

// "Now asking": the part under way and the question number, from either
// runner — ui:progress (vi, per part) or the question engine (en, the
// global number across the paced questions).
export function nowAsking({ progress, phaseProgress, planPhases }) {
  if (progress && Array.isArray(progress.parts)) {
    const current = progress.parts.find((p) => p.status === 'current')
    if (!current) return null
    return {
      kind: PART_KIND[current.phase] || current.phase,
      index: current.index,
      total: current.total,
    }
  }
  if (!phaseProgress || phaseProgress.finished || !phaseProgress.currentPhaseId) return null
  if (!phaseProgress.qNum) return null
  const phase = (planPhases || []).find((p) => p.id === phaseProgress.currentPhaseId)
  return { kind: phase?.kind || 'qa', index: phaseProgress.qNum, total: phaseProgress.qTotal }
}
