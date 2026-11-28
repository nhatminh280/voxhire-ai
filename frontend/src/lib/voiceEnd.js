// When the AI interview ends the Orchestrator tells the AI to say its goodbye in the same step, so the candidate page
// keeps playing the AI's voice until the AI has finished (or left, or a cap passes) before showing the thank-you page.
export const FAREWELL_QUIET_MS = 1000 // the AI not speaking for this long means it has finished
export const FAREWELL_CAP_MS = 15000 // never hold the thank-you page back longer than this after the end is seen

/** Call only once the session has ended. `endedAt`/`now`/`quietSince` are ms timestamps; `quietSince` is null while the AI speaks. */
export function farewellDone({ endedAt, now, agentPresent, agentState, quietSince }) {
  if (!agentPresent) return true
  if (agentState !== 'speaking' && quietSince != null && now - quietSince >= FAREWELL_QUIET_MS) return true
  return now - endedAt >= FAREWELL_CAP_MS
}
