// Which server events change what the HR case list shows (phase, reschedule request, integrity counts, live alert,
// report / roll-up). `integrity` (one per browser/server proctor event) and `ai_notice` are not among them.
export const LIST_EVENTS = new Set([
  'phase_changed', 'reschedule_requested', 'report_ready', 'rollup_ready',
  'integrity_updated', 'risk_alert', 'oa_submitted',
])

// Trailing-edge debounce: a burst of calls runs fn once, `ms` after the last one.
export function debounced(fn, ms = 1000) {
  let t = null
  const run = (...args) => {
    if (t) clearTimeout(t)
    t = setTimeout(() => { t = null; fn(...args) }, ms)
  }
  run.cancel = () => { if (t) clearTimeout(t); t = null }
  return run
}
