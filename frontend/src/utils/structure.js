// Session structure editing helpers (SOW-01 §4, SOW-10 F3.4). Pure.

export const PHASE_KINDS = [
  'intro', 'qa', 'behavioral', 'quiz', 'coding', 'project', 'conversation', 'closing',
]
export const QUESTION_KINDS = new Set(['qa', 'behavioral'])
export const PROBLEM_KINDS = new Set(['quiz', 'coding', 'project'])
// AI-led voice phases are untimed (D11); everything else may carry minutes.
const UNTIMED_AI_KINDS = new Set(['intro', 'qa', 'behavioral', 'closing'])

export function hasMinutes(mode, kind) {
  return !(mode === 'ai_led' && UNTIMED_AI_KINDS.has(kind))
}

export function newPhase(phases, kind = 'qa') {
  let n = phases.length + 1
  while (phases.some((p) => p.id === `p${n}`)) n += 1
  return { id: `p${n}`, kind, minutes: null, refs: null }
}

export function bankRef(item) {
  return `${item.id}@${item.version}`
}

// The PUT body: drop minutes where they are not allowed and empty refs.
export function toStructure(mode, phases) {
  return {
    version: 1,
    phases: phases.map((p) => {
      const refs = {}
      if (QUESTION_KINDS.has(p.kind) && p.refs?.question_set) refs.question_set = p.refs.question_set
      if (PROBLEM_KINDS.has(p.kind) && p.refs?.problems?.length) refs.problems = p.refs.problems
      return {
        id: p.id,
        kind: p.kind,
        minutes: hasMinutes(mode, p.kind) && p.minutes ? Number(p.minutes) : null,
        refs: Object.keys(refs).length ? refs : null,
      }
    }),
  }
}
