// HR live questions on the observer page: which parts can take a question
// right now, and the observer's queue (ui:hr_questions) merged with what the
// page itself just sent. Pure helpers, unit-tested.
//
// Two session runners, never mixed — the session language decides it:
//  * Orchestrator (vi): ui:progress lists the parts (quiz / qa / coding);
//    only the Q&A part takes HR questions, while it is running or to come.
//  * Question engine (en): the plan's quiz / qa phases, placed against the
//    engine's progress (ui:phase_changed). Without the engine there is no
//    queue at all.

const KIND_OF_PART = { quiz: 'quiz', qa: 'qa', coding: 'coding', project: 'coding', closing: 'closing' }
const PACED = new Set(['quiz', 'qa'])

export const HR_STATUS_LABEL = {
  sending: 'Sending…',
  pending: 'Waiting for the interviewer…',
  queued: 'Queued',
  asked: 'Asked',
  skipped: 'Skipped',
  not_reached: 'Not reached (time ran out)',
  rejected: 'Refused',
}

const PART_TITLE = { quiz: 'Quiz', qa: 'Q&A', coding: 'Coding', project: 'Project', closing: "Candidate's questions" }

// → [{ id, kind, title, status, selectable, reason }]
export function hrQuestionParts({ progress, planPhases, phaseProgress, engineOn }) {
  if (progress && Array.isArray(progress.parts)) {
    return progress.parts.map((part) => {
      const kind = KIND_OF_PART[part.phase] || part.phase
      let reason = null
      if (part.status === 'done') reason = 'Already over'
      else if (kind !== 'qa') {
        reason = kind === 'quiz' ? 'The quiz is on screen'
          : kind === 'closing' ? 'The candidate asks here' : 'Coding problems are fixed'
      }
      else if (!progress.accepts_hr_questions) reason = 'Last minutes of Q&A'
      return {
        id: part.phase,
        kind,
        title: PART_TITLE[part.phase] || part.phase,
        status: part.status,
        selectable: reason === null,
        reason,
      }
    })
  }
  const paced = (Array.isArray(planPhases) ? planPhases : []).filter((p) => PACED.has(p.kind))
  const currentIdx = paced.findIndex((p) => p.id === phaseProgress?.currentPhaseId)
  return paced.map((phase, i) => {
    let status = 'upcoming'
    if (phaseProgress?.finished) status = 'done'
    else if (currentIdx >= 0 && i < currentIdx) status = 'done'
    else if (i === currentIdx) status = 'current'
    let reason = null
    if (!engineOn) reason = 'No question queue in this session'
    else if (status === 'done') reason = 'Already over'
    return {
      id: phase.id,
      kind: phase.kind,
      title: phase.title || PART_TITLE[phase.kind] || phase.kind,
      status,
      selectable: reason === null,
      reason,
    }
  })
}

// The worker's list is the truth for every id it knows; the page's own
// entries (sending / pending, or a vi 'queued' answer) stay until it does.
export function mergeHrItems(local, remote) {
  const fromRoom = Array.isArray(remote) ? remote : []
  const known = new Set(fromRoom.map((item) => item.id))
  const mine = (Array.isArray(local) ? local : []).filter((item) => item.id && !known.has(item.id))
  return [...fromRoom, ...mine]
}

export function upsertHrItem(items, item) {
  const list = Array.isArray(items) ? items : []
  const at = list.findIndex((x) => x.id === item.id)
  if (at < 0) return [...list, item]
  const next = [...list]
  next[at] = { ...list[at], ...item }
  return next
}

// HR's rail (question-engine sessions): the plan phases plus the observer's
// accepted questions at the end of their phase, so the engine's ask /
// answered events (keyed by question id) light them up like planned ones.
export function withHrQuestions(phases, items) {
  if (!Array.isArray(phases)) return phases
  const accepted = (Array.isArray(items) ? items : []).filter(
    (i) => i.id && i.status !== 'rejected' && i.status !== 'sending' && i.status !== 'pending',
  )
  if (!accepted.length) return phases
  return phases.map((phase) => {
    const extra = accepted
      .filter((i) => i.phase === phase.id)
      .map((i) => ({ id: i.id, text: `HR · ${i.text}` }))
    return extra.length ? { ...phase, questions: [...(phase.questions || []), ...extra] } : phase
  })
}
