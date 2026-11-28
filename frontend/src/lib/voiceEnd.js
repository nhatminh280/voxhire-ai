// When the AI interview ends the Orchestrator tells the AI to say its goodbye in the same step, so the candidate page
// keeps playing the AI's voice until the AI has finished (or left, or a cap passes) before showing the thank-you page.
export const FAREWELL_QUIET_MS = 1000 // after the AI has spoken, not speaking for this long means it has finished
export const FAREWELL_CAP_MS = 15000 // never hold the thank-you page back longer than this after the end is seen
export const FAREWELL_PRESPEECH_MS = 5000 // the AI never started a goodbye within this long: stop waiting

/**
 * Call only once the session has ended. `endedAt`/`now`/`quietSince` are ms timestamps; `spoken` is true once the AI was
 * seen speaking after the end; `quietSince` is null while it speaks (and until it has spoken).
 */
export function farewellDone({ endedAt, now, agentPresent, agentState, quietSince, spoken }) {
  if (!agentPresent) return true
  if (now - endedAt >= FAREWELL_CAP_MS) return true
  if (spoken) return agentState !== 'speaking' && quietSince != null && now - quietSince >= FAREWELL_QUIET_MS
  return now - endedAt >= FAREWELL_PRESPEECH_MS
}

/** Which status line the live screen shows: once the session has ended, listening/thinking give way to a neutral text. */
export function statusKey({ aiState, ended }) {
  if (ended && (aiState === 'listening' || aiState === 'thinking')) return 'ending'
  return aiState
}
