// "What does HR do next on this case?" — one line for the candidate list and the one primary button on the case page.
// UI-only and derived: it reads the case payload as the API sends it (state, hr_decision, needs_action…), stores nothing.
//   → { text, order, go, urgent }
//     order: the phase it is about (null = the whole case)
//     go:    'phase' (open that phase on the case page) · 'report' (final report) · null (nothing to do, just wait)
//     urgent: HR is the one blocking the flow
import { fmtTime } from '../lib/format.js'

const P = (s) => `P${s.order}`

export function nextStep(c) {
  const ss = c.sessions || []
  if (c.completed_at) {
    if ((c.needs_action || []).includes('outcome_mail_failed')) return { text: 'Outcome mail failed — resend', order: null, go: 'report', urgent: true }
    return { text: `Completed · ${c.final_decision || '—'}`, order: null, go: null, urgent: false }
  }
  const paused = ss.find((s) => s.voice?.hr_decision)
  if (paused) return { text: `${P(paused)} AI screening paused — decide`, order: paused.order, go: 'phase', urgent: true }
  const resch = ss.find((s) => s.reschedule_request)
  if (resch) return { text: `${P(resch)} reschedule request — answer`, order: resch.order, go: 'phase', urgent: true }
  const review = ss.find((s) => s.state === 'done' && !s.hr_decision)
  if (review) return { text: `Review ${P(review)} results`, order: review.order, go: 'phase', urgent: true }
  const expired = ss.find((s) => s.state === 'expired')
  if (expired) return { text: `${P(expired)} invite expired — reschedule`, order: expired.order, go: 'phase', urgent: true }
  const failed = ss.find((s) => s.state === 'done' && s.hr_decision === 'fail')
  if (failed) return { text: `${P(failed)} failed — close the case`, order: failed.order, go: 'phase', urgent: true }

  const cur = ss.find((s) => s.order === c.current_order)
  if (!cur || ss.every((s) => ['done', 'skipped'].includes(s.state) && s.hr_decision !== 'hold')) {
    return { text: 'Make the final decision', order: null, go: 'report', urgent: true }
  }
  switch (cur.state) {
    case 'not_set_up': return { text: `Set up ${P(cur)}`, order: cur.order, go: 'phase', urgent: true }
    case 'ready': case 'canceled': return { text: `Send the ${P(cur)} invite`, order: cur.order, go: 'phase', urgent: true }
    case 'invited': return { text: cur.scheduled_at ? `${P(cur)} · ${fmtTime(cur.scheduled_at)}` : `${P(cur)} · waiting for the candidate`, order: cur.order, go: null, urgent: false }
    case 'in_progress': return { text: `${P(cur)} live now`, order: cur.order, go: 'phase', urgent: false }
    case 'evaluating': return { text: `${P(cur)} evaluating…`, order: cur.order, go: null, urgent: false }
    case 'done': return { text: `Decide on ${P(cur)}`, order: cur.order, go: 'phase', urgent: true } // hold
    default: return { text: '—', order: cur.order, go: null, urgent: false }
  }
}
