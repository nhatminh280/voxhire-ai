// Single-flight guard: while a run is open (until reset), a second call does nothing and returns undefined.
// The caller resets when the action may be tried again (e.g. after a failed request).
export function createOnce() {
  let busy = false
  return {
    run(fn) {
      if (busy) return undefined
      busy = true
      return fn()
    },
    reset() { busy = false },
  }
}
