// Phase state → available actions (SOW-08 §3). Pure, unit-tested. Labels live in the dictionaries
// (t('phase.<code>'), t('state.<code>')); PHASES / STATES are the codes they must cover.
export const PHASES = ['oa', 'screening', 'interview']
export const STATES = ['not_set_up', 'ready', 'invited', 'expired', 'in_progress', 'evaluating', 'done', 'canceled', 'skipped']
// The orchestrator notice kinds HR can see (NotifyHr(kind=...) in ai-services/app/orchestrator/fsm); t('notify.<kind>').
export const NOTIFY_KINDS = [
  'scheduled', 'late_join', 'joined_early', 'disconnected', 'candidate_back', 'rejoined', 'needs_decision', 'rescheduled',
  'ai_degraded', 'agent_failed', 'worker_lost', 'rescore_failed', 'evaluation_failed', 'needs_review', 'report_ready',
  'episode', 'canceled', 'interviewer_joined', 'interviewer_left', 'hr_timeout',
]

// A mail status from the backend ("sent", "sending", "failed: <smtp error>", "skipped: open link", "not sent (...)")
// → the code of the mail.<code> label.
export function mailStatusKey(status) {
  const s = String(status || '')
  if (s === 'sent' || s === 'sending') return s
  if (s.startsWith('failed')) return 'failed'
  if (s.startsWith('skipped')) return 'skipped'
  if (s.startsWith('not sent')) return 'not_sent'
  return 'unknown'
}
export const MAIL_STATUSES = ['sent', 'sending', 'failed', 'skipped', 'not_sent', 'unknown']

// Legacy label maps: still imported by pages outside the HR case screens (interviewer, candidate, final report);
// the task that translates them deletes these.
export const PHASE_TITLE = { oa: 'Online assessment', screening: 'Screening', interview: 'Interview' }
export const STATE_LABEL = {
  not_set_up: 'Not set up', ready: 'Ready', invited: 'Invited', expired: 'Expired', in_progress: 'In progress',
  evaluating: 'Evaluating', done: 'Done', canceled: 'Canceled', skipped: 'Skipped',
}

export function actions(s, caseCompleted = false) {
  if (caseCompleted) return []
  const a = []
  switch (s.state) {
    case 'not_set_up': case 'ready': a.push('save', 'invite', 'skip'); break
    case 'invited': a.push('timeline', 'cancel', 'people'); if (s.reschedule_request) a.push('answer_request'); break
    case 'expired': a.push('timeline', 'cancel', 'skip'); break
    case 'canceled': a.push('save', 'invite', 'skip'); break
    case 'in_progress': a.push('watch', 'end'); if (s.type === 'oa') a.push('extend'); break
    case 'done':
      a.push('report', 'evaluate')
      if (s.hr_decision === 'pass') a.push('schedule_next')
      if (s.hr_decision === 'fail') a.push('close_case')
      break
    case 'skipped': a.push('unskip'); break
    default:
  }
  return a
}

export const editable = (s) => ['not_set_up', 'ready', 'canceled', 'expired'].includes(s.state)

export function stepClass(s) {
  if (s.state === 'skipped') return 'skip'
  if (s.state === 'done' && s.hr_decision === 'fail') return 'fail'
  if (s.state === 'done') return 'done'
  if (['invited', 'in_progress', 'evaluating', 'expired'].includes(s.state)) return 'run'
  return ''
}

// Proctoring (#29). The candidate page runs the detectors when the backend's entry says so: `proctoring` is the
// profile, already "off" for a phase the backend does not proctor (Phase 2 with P2_PROCTORING off, a consent from before
// the change, profile off).
export const proctoringOn = (info) => !!info && !!info.proctoring && info.proctoring !== 'off'
// HR: the phase has a profile to pick (Phase 1/3 always; Phase 2 while the backend allows it).
export const profileEditable = (s) => (s?.proctoring_allowed ?? s?.type !== 'screening') === true
// HR: a Phase 2 that is not proctored shows a "not proctored" pill (Phase 1/3 as before: their profile says it).
export const notProctored = (s) => s?.type === 'screening' && s?.proctored !== true
