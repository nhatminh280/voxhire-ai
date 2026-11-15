// Evidence frames of an integrity event (SOW-13 P7): 7 camera frames at 1 s
// spacing over [start − 3 s, start + 3 s], each the buffered frame nearest
// its target time. Pure (no DOM): utils/frameBuffer.js keeps the frames.
//
// A frame is { t, blob } — t = when it was captured (Date.now(), ms), on the
// same clock as the event's started_ts.

export const EVIDENCE_OFFSETS_MS = [-3000, -2000, -1000, 0, 1000, 2000, 3000]
// A frame further than this from its target time is not used for it (the
// buffer captures ~2 fps; a gap means the capture stalled there).
export const MAX_FRAME_GAP_MS = 700

// → [{ frame, offsetMs }] in target order; offsetMs = the frame's own
// offset from startedTs (ms), sent to the server with the frame. A target
// with no frame close enough is skipped; a frame is used once.
export function selectFrames(
  frames,
  startedTs,
  { offsets = EVIDENCE_OFFSETS_MS, maxGapMs = MAX_FRAME_GAP_MS } = {},
) {
  const used = new Set()
  const picked = []
  for (const offset of offsets) {
    const target = startedTs + offset
    let best = null
    for (const frame of frames || []) {
      if (used.has(frame)) continue
      const gap = Math.abs(frame.t - target)
      if (gap <= maxGapMs && (best === null || gap < Math.abs(best.t - target))) best = frame
    }
    if (best) {
      used.add(best)
      picked.push({ frame: best, offsetMs: Math.round(best.t - startedTs) })
    }
  }
  return picked
}

// Whether the buffer already holds a frame at or after `t` (ms) — the last
// target (start + 3 s) must exist before the frames are picked.
export function hasFramesUntil(frames, t) {
  return (frames || []).some((frame) => frame.t >= t)
}

// The time the last evidence frame is taken (ms).
export function evidenceEnd(startedTs, offsets = EVIDENCE_OFFSETS_MS) {
  return startedTs + Math.max(...offsets)
}
