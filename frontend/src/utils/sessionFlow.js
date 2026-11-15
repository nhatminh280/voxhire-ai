// The candidate room's view of a session run from its snapshot (SOW-03,
// SOW-08, task 3.17b): pause / resume, a line shown as text when its audio
// failed, and the timed OA phase on screen. Pure, so node:test covers it.

function finite(v) {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

export function initialSessionFlow() {
  return { paused: false, pauseReason: null, shownText: null, test: null }
}

export function applySessionEvent(state, msg, clientNowMs = Date.now()) {
  if (!msg || typeof msg.type !== 'string') return state
  switch (msg.type) {
    case 'ui:paused':
      return { ...state, paused: true, pauseReason: msg.reason ?? null }
    case 'ui:resumed':
      return { ...state, paused: false, pauseReason: null }
    case 'ui:show_text': {
      const text = typeof msg.text === 'string' ? msg.text.trim() : ''
      return text ? { ...state, shownText: text } : state
    }
    case 'ui:phase': {
      const serverNow = finite(msg.server_now)
      return {
        ...state,
        test: {
          phaseId: msg.phase_id ?? null,
          kind: msg.kind ?? null,
          deadline: finite(msg.deadline),
          // server-minus-client clock (s): two machines show the same time left
          offset: serverNow === null ? 0 : serverNow - clientNowMs / 1000,
        },
      }
    }
    default:
      return state
  }
}

export function dismissShownText(state) {
  return state.shownText ? { ...state, shownText: null } : state
}

// Whole seconds left on the OA phase by the server clock; null = untimed.
export function testSecondsLeft(test, clientNowMs = Date.now()) {
  if (!test || test.deadline === null) return null
  return Math.max(0, Math.round(test.deadline - (clientNowMs / 1000 + (test.offset ?? 0))))
}

export function formatClock(seconds) {
  if (seconds === null || seconds === undefined) return ''
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

// An AI-led session reads questions and records answers: the candidate closes
// each answer with the Done button (or Space) — the worker relays it.
export function isAiLed(view) {
  return view?.session_mode === 'ai_led'
}

export const ANSWER_DONE = { type: 'candidate:answer_done' }

// join-token 409s: another tab holds the session, or the questions' audio is
// still being prepared (task 3.14) — two different screens.
export function joinConflict(errorDetail) {
  const code = errorDetail && typeof errorDetail === 'object' ? errorDetail.code : null
  return code === 'audio_pending' ? 'preparing' : 'locked'
}
