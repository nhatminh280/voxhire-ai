// One detector condition (looking away, a second face, a phone in frame)
// tracked as ONE integrity event per episode (SOW-13 P7). Pure: the caller
// samples the condition and gets two callbacks —
//   onStart(startedTs, now)  once the condition has lasted `thresholdMs`;
//                            startedTs = when it STARTED (not when the
//                            threshold fired);
//   onEnd(endedTs, startedTs) once it has been gone for longer than the
//                            grace; endedTs = the last sample it was still
//                            present.
// A gap no longer than `startGraceMs` (before the event is reported) or
// `endGraceMs` (after) is bridged, so a detector that flickers for a frame
// neither resets the threshold nor splits one episode into several events.

export function createEpisode({
  thresholdMs = 0,
  startGraceMs = 0,
  endGraceMs = 0,
  onStart,
  onEnd,
} = {}) {
  let since = null // when the condition started (null = absent)
  let lastSeen = null // the last sample it was present
  let open = false // reported (the threshold passed)

  const reset = () => {
    since = null
    lastSeen = null
    open = false
  }

  return {
    update(present, now) {
      if (present) {
        if (since === null) since = now
        lastSeen = now
        if (!open && now - since >= thresholdMs) {
          open = true
          onStart?.(since, now)
        }
        return
      }
      if (since === null) return
      if (now - lastSeen <= (open ? endGraceMs : startGraceMs)) return
      if (open) onEnd?.(lastSeen, since)
      reset()
    },
    // Monitoring stops while the condition is still on: it ends now.
    close(now) {
      if (open) onEnd?.(now, since)
      reset()
    },
    isOpen: () => open,
  }
}
