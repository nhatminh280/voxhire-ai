// Interview structure v2 (create form): five parts HR switches on or off,
// in a fixed run order. Form state <-> backend InterviewConfig.sections
// (backend/app/schemas/plan.py). Pure helpers, unit-tested.

export const MAX_HR_QUESTIONS = 10
export const MAX_FACTS = 20
export const MAX_AI_QUESTIONS = 10

// Run order — the structure modal and the plan follow it.
export const PARTS = [
  {
    key: 'intro', kind: 'spoken', title: 'Warm-up', subtitle: 'Giao lưu — rapport, no assessment',
    defaults: { minutes: '5', aiQuestions: '2' },
  },
  {
    key: 'technical', kind: 'spoken', title: 'Technical', subtitle: 'Hỏi technical — skills from the JD and the CV',
    defaults: { minutes: '15', aiQuestions: '4' },
  },
  {
    key: 'behavioral', kind: 'spoken', title: 'Behavioural', subtitle: 'Hỏi behaviour — past situations (STAR)',
    defaults: { minutes: '10', aiQuestions: '2' },
  },
  {
    key: 'assignment', kind: 'test', title: 'Test', subtitle: 'Bài làm — coding task or multiple-choice quiz',
    defaults: { minutes: '30' },
  },
  {
    key: 'candidate_questions', kind: 'closing', title: "Candidate's questions",
    subtitle: 'Cho ứng viên hỏi lại — answered only from your facts',
    defaults: { minutes: '5' },
  },
]

export function defaultStructure() {
  const s = {}
  for (const part of PARTS) {
    s[part.key] = { enabled: true, minutes: part.defaults.minutes }
    if (part.kind === 'spoken') Object.assign(s[part.key], { aiQuestions: part.defaults.aiQuestions, questions: [] })
    if (part.kind === 'closing') s[part.key].facts = []
    if (part.kind === 'test') {
      Object.assign(s[part.key], { kind: 'auto', codingMode: 'auto', count: '', difficulty: 'auto' })
    }
  }
  return s
}

function int(value) {
  const n = Number.parseInt(value, 10)
  return Number.isFinite(n) ? n : null
}

function cleanList(list) {
  const seen = new Set()
  const out = []
  for (const raw of list || []) {
    const text = String(raw ?? '').trim()
    if (!text || seen.has(text.toLowerCase())) continue
    seen.add(text.toLowerCase())
    out.push(text)
  }
  return out
}

// Form state -> backend `sections`.
export function toApiSections(structure) {
  const out = {}
  for (const part of PARTS) {
    const s = structure[part.key]
    const api = { enabled: Boolean(s.enabled) }
    const minutes = int(s.minutes)
    if (minutes) api.minutes = minutes
    if (part.kind === 'spoken') {
      const ai = int(s.aiQuestions)
      if (ai !== null) api.ai_questions = ai
      api.questions = cleanList(s.questions).slice(0, MAX_HR_QUESTIONS)
    } else if (part.kind === 'closing') {
      api.facts = cleanList(s.facts).slice(0, MAX_FACTS)
    } else {
      api.kind = s.kind
      api.coding_mode = s.kind === 'cognitive' ? 'auto' : s.codingMode
      api.difficulty = s.difficulty
      const count = int(s.count)
      if (count) api.count = count
    }
    out[part.key] = api
  }
  return out
}

// What the form would send that is wrong — [] when it can be submitted.
export function structureErrors(structure) {
  const errors = []
  const on = PARTS.filter((p) => structure[p.key].enabled)
  if (!on.some((p) => p.key === 'technical' || p.key === 'behavioral' || p.key === 'assignment')) {
    errors.push('Keep at least one of Technical, Behavioural or Test — otherwise there is nothing to assess.')
  }
  for (const part of on) {
    const s = structure[part.key]
    const minutes = int(s.minutes)
    const [lo, hi] = part.kind === 'test' ? [5, 120] : part.kind === 'closing' ? [1, 30] : [1, 60]
    if (s.minutes !== '' && (minutes === null || minutes < lo || minutes > hi)) {
      errors.push(`${part.title}: minutes must be between ${lo} and ${hi}.`)
    }
    if (part.kind === 'spoken') {
      const ai = int(s.aiQuestions)
      if (s.aiQuestions !== '' && (ai === null || ai < 0 || ai > MAX_AI_QUESTIONS)) {
        errors.push(`${part.title}: the AI can add 0 to ${MAX_AI_QUESTIONS} questions.`)
      }
      if ((ai ?? 0) === 0 && !cleanList(s.questions).length) {
        errors.push(`${part.title}: add your own questions or let the AI add some.`)
      }
      if (s.questions.some((q) => q.trim().length > 300)) errors.push(`${part.title}: a question is over 300 characters.`)
    }
    if (part.kind === 'test') {
      const count = int(s.count)
      if (s.count !== '' && s.count !== undefined) {
        const [cLo, cHi] = s.kind === 'cognitive' ? [3, 30] : [1, s.codingMode === 'project' ? 2 : 5]
        if (count === null || count < cLo || count > cHi) {
          errors.push(`Test: ${s.kind === 'cognitive' ? 'questions' : 'problems'} must be between ${cLo} and ${cHi}.`)
        }
      }
    }
    if (part.kind === 'closing' && s.facts.some((f) => f.trim().length > 300)) {
      errors.push(`${part.title}: a fact is over 300 characters.`)
    }
  }
  return errors
}

const KIND_LABEL = { auto: 'chosen by the AI from the JD', coding: 'coding task', cognitive: 'multiple-choice quiz' }
const MODE_LABEL = { auto: 'type by level and role', dsa: 'algorithms (DSA)', project: 'project (AI assistant on)' }

// The structure modal: one row per enabled part, in run order.
export function structureSummary(structure) {
  const rows = []
  let total = 0
  for (const part of PARTS) {
    const s = structure[part.key]
    if (!s.enabled) continue
    const minutes = int(s.minutes)
    if (minutes) total += minutes
    const details = []
    if (part.kind === 'spoken') {
      const hr = cleanList(s.questions)
      if (hr.length) details.push(`${hr.length} question${hr.length > 1 ? 's' : ''} of yours, asked word for word first`)
      const ai = int(s.aiQuestions)
      details.push(ai === 0 ? 'no AI questions' : `${ai ?? 'a few'} more written by the AI`)
    } else if (part.kind === 'closing') {
      const facts = cleanList(s.facts)
      details.push(facts.length
        ? `the AI answers only from your ${facts.length} fact${facts.length > 1 ? 's' : ''}; anything else goes to HR`
        : 'no facts given: the AI defers every question to HR')
    } else {
      details.push(KIND_LABEL[s.kind])
      if (s.kind !== 'cognitive') details.push(MODE_LABEL[s.codingMode])
      const count = int(s.count)
      if (count) details.push(`${count} ${s.kind === 'cognitive' ? 'questions' : count > 1 ? 'problems' : 'problem'}`)
      if (s.difficulty !== 'auto') details.push(`${s.difficulty} difficulty`)
    }
    rows.push({ key: part.key, title: part.title, minutes, details, questions: part.kind === 'spoken' ? cleanList(s.questions) : [] })
  }
  const skipped = PARTS.filter((p) => !structure[p.key].enabled).map((p) => p.title)
  return { rows, total, skipped }
}
