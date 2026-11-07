// HR hand edit of a draft's question set (issue 4B): plan <-> editor state
// <-> the backend's PUT /interviews/{id}/plan/questions body.
//
// Only the questions inside the plan's existing phases are editable. Must-ask
// questions (required: true) are shown locked and never sent — the backend
// keeps them from the stored plan. The checks below mirror the backend's, so
// the Save button can explain a problem before the round trip.

export const MAX_EDITED_QUESTIONS = 10 // per phase, must-ask ones excluded
export const MAX_QUESTION_LENGTH = 500

let nextKey = 0
const newKey = () => `q${++nextKey}`

// Editor state: [{ id, kind, title, locked: [question], questions: [{ key,
// text, competency, probe }] }]. `key` is a stable React key for reordering.
export function toEditable(plan) {
  return (plan?.phases || []).map((phase) => ({
    id: phase.id,
    kind: phase.kind,
    title: phase.title,
    locked: (phase.questions || []).filter((q) => q.required),
    questions: (phase.questions || [])
      .filter((q) => !q.required)
      .map((q) => ({
        key: newKey(),
        text: q.text,
        competency: q.competency || null,
        probe: q.probe || null,
      })),
  }))
}

export function blankQuestion() {
  return { key: newKey(), text: '', competency: null, probe: null }
}

// `list` with item `i` moved by `delta` (-1 up, +1 down); out of range → same.
export function moveItem(list, i, delta) {
  const j = i + delta
  if (j < 0 || j >= list.length) return list
  const out = [...list]
  ;[out[i], out[j]] = [out[j], out[i]]
  return out
}

const sameText = (text) => text.trim().toLowerCase().split(/\s+/).join(' ')

// The PUT body. Blank questions are dropped (an empty "+ Add" row is not an
// error); competency / probe ride along so an edited question keeps its tag.
export function toApiEdit(phases) {
  return {
    phases: phases.map((phase) => ({
      id: phase.id,
      questions: phase.questions
        .filter((q) => q.text.trim())
        .map((q) => ({
          text: q.text.trim(),
          ...(q.competency ? { competency: q.competency } : {}),
          ...(q.probe ? { probe: q.probe } : {}),
        })),
    })),
  }
}

// Human-readable reasons the edit cannot be saved yet; [] when it can.
export function editProblems(phases) {
  const problems = []
  const seen = new Set()
  const body = toApiEdit(phases)
  phases.forEach((phase, i) => {
    const sent = body.phases[i].questions
    if (!phase.locked.length && !sent.length) {
      problems.push(`"${phase.title}" needs at least one question.`)
    }
    if (sent.length > MAX_EDITED_QUESTIONS) {
      problems.push(
        `"${phase.title}" has more than ${MAX_EDITED_QUESTIONS} questions.`,
      )
    }
    for (const q of [...phase.locked, ...sent]) {
      if (q.text.length > MAX_QUESTION_LENGTH) {
        problems.push(`A question is longer than ${MAX_QUESTION_LENGTH} characters.`)
      }
      const key = sameText(q.text)
      if (seen.has(key)) problems.push(`Duplicate question: "${q.text.slice(0, 80)}"`)
      seen.add(key)
    }
  })
  return problems
}

// True when the editor would save something different from `plan`.
export function isDirty(plan, phases) {
  return JSON.stringify(toApiEdit(toEditable(plan))) !== JSON.stringify(toApiEdit(phases))
}
