// The per-frame look-away rule of the browser check (proctor.js), as a pure step so it can be tested with scripted frames.
// It mirrors the evaluated detector (ai-services/evaluation/proctor_video/browser_eye.py): a run is "away" when the face
// is missing, the head is off the calibrated baseline, or the eyes are off their baseline; a mark opens after `gazeMs`
// away and closes after 1 s back. Whether the mark is eyes only is decided over the WHOLE episode: it opens as `eyes`
// (head in range all along) and, if the head turns or the face leaves later in the same episode, the end carries the
// final reason (`head_turned`; `no_face` after a continuous absence of `gazeMs`) so the backend can upgrade it to counted.
import { eyesAway } from './eyeGaze.js'

export const BACK_MS = 1000 // away this long without a return closes the mark

/** A fresh state; one per page session. */
export function newGazeState() {
  return { awayFrom: null, runHead: false, runNoFace: false, noFaceFrom: null, backFrom: null, openReason: null }
}

/** True when this frame's face is missing or the head is off the baseline. */
export function headAwayNow(n, pose, base, cfg) {
  return n === 0 || !!(pose && (Math.abs(pose.yaw - base.yaw) > cfg.yawLimit || Math.abs(pose.pitch - base.pitch) > cfg.pitchLimit))
}

/** Details to send when the open mark ends: the upgraded reason, or undefined when the open-time reason stands. */
export function gazeEndDetails(state) {
  if (state.openReason !== 'eyes' || !(state.runHead || state.runNoFace)) return undefined
  return { reason: state.runNoFace ? 'no_face' : 'head_turned' }
}

/**
 * One frame. `frame` = { n (faces), pose, eyes, now, open (a gaze_away mark is open) }; `cfg` = { base, eyeBase, yawLimit,
 * pitchLimit, gazeMs }. Returns { start: { at, reason } | null, end: { at, details } | null } and updates `state`.
 */
export function gazeStep(state, frame, cfg) {
  const { n, pose, eyes, now, open } = frame
  const headAway = headAwayNow(n, pose, cfg.base, cfg)
  const away = headAway || eyesAway(eyes, cfg.eyeBase)
  const out = { start: null, end: null }
  if (away) {
    state.backFrom = null
    if (state.awayFrom == null) {
      state.awayFrom = now
      if (!open) { state.runHead = false; state.runNoFace = false; state.noFaceFrom = null } // inside an open episode a short return keeps what it was
    }
    state.runHead ||= headAway
    // no_face only for a real absence (as long as the look-away time), not a tracking blip of a frame or two
    state.noFaceFrom = n === 0 ? (state.noFaceFrom ?? now) : null
    if (n === 0 && now - state.noFaceFrom >= cfg.gazeMs) state.runNoFace = true
    if (now - state.awayFrom >= cfg.gazeMs && !open) {
      const reason = n === 0 ? 'no_face' : state.runHead ? 'head_turned' : 'eyes'
      state.openReason = reason
      out.start = { at: state.awayFrom, reason }
    }
  } else {
    state.awayFrom = null
    state.noFaceFrom = null
    if (open) {
      state.backFrom ??= now
      if (now - state.backFrom >= BACK_MS) {
        out.end = { at: state.backFrom, details: gazeEndDetails(state) }
        state.openReason = null
        state.backFrom = null
      }
    }
  }
  return out
}
