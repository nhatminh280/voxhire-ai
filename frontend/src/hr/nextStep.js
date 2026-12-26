// "What does HR do next on this case?" — one line for the candidate list and the one primary button on the case page.
// UI-only and derived: it reads the case payload as the API sends it (state, hr_decision, needs_action…), stores nothing.
//   → { key, vars, order, go, urgent }
//     key/vars: i18n text under hr.next.* (render with stepText)
//     order:    the phase it is about (null = the whole case)
//     go:       'phase' (open that phase on the case page) · 'report' (final report) · null (nothing to do, just wait)
//     urgent:   HR is the one blocking the flow
const step = (key, order, go, urgent, vars = {}) => ({ key, vars: { n: order, ...vars }, order, go, urgent })

export function nextStep(c) {
  const ss = c.sessions || []
  if (c.completed_at) {
    if ((c.needs_action || []).includes('outcome_mail_failed')) return step('mailFailed', null, 'report', true)
    return step('completed', null, null, false, { decision: c.final_decision })
  }
  const paused = ss.find((s) => s.voice?.hr_decision)
  if (paused) return step('paused', paused.order, 'phase', true)
  const resch = ss.find((s) => s.reschedule_request)
  if (resch) return step('reschedule', resch.order, 'phase', true)
  const review = ss.find((s) => s.state === 'done' && !s.hr_decision)
  if (review) return step('review', review.order, 'phase', true)
  const expired = ss.find((s) => s.state === 'expired')
  if (expired) return step('expired', expired.order, 'phase', true)
  const failed = ss.find((s) => s.state === 'done' && s.hr_decision === 'fail')
  if (failed) return step('failed', failed.order, 'phase', true)

  const cur = ss.find((s) => s.order === c.current_order)
  if (!cur || ss.every((s) => ['done', 'skipped'].includes(s.state) && s.hr_decision !== 'hold')) return step('final', null, 'report', true)
  switch (cur.state) {
    case 'not_set_up': return step('setUp', cur.order, 'phase', true)
    case 'ready': case 'canceled': return step('send', cur.order, 'phase', true)
    case 'invited': return cur.scheduled_at ? step('invited', cur.order, null, false, { at: cur.scheduled_at }) : step('waiting', cur.order, null, false)
    case 'in_progress': return step('live', cur.order, 'phase', false)
    case 'evaluating': return step('evaluating', cur.order, null, false)
    case 'done': return step('decide', cur.order, 'phase', true) // hold
    default: return step('none', cur.order, null, false)
  }
}

// The step as text: t is the i18n function, fmt formats an ISO time in the UI language.
export const stepText = (st, t, fmt) => t(`hr.next.${st.key}`, {
  ...st.vars,
  at: st.vars.at ? fmt(st.vars.at) : undefined,
  decision: st.vars.decision ? t(`hr.decision.${st.vars.decision}`) : '—',
})
