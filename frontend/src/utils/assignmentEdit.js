// HR hand edit of a draft's test (coding problems / cognitive quiz). Pure
// helpers between the stored assignment and the editor's state, unit-tested.
// The backend re-checks every rule (app/services/assignment_edit.py); the
// checks here only catch what the server cannot see (malformed JSON in a
// test case) and give HR the message before a round trip.

export const MAX_PROBLEMS = 5
export const MAX_QUIZ_QUESTIONS = 30
export const LETTERS = ['A', 'B', 'C', 'D']

let seq = 0
const nextKey = () => `k${(seq += 1)}`

const json = (value) => {
  try {
    return JSON.stringify(value === undefined ? null : value)
  } catch {
    return 'null'
  }
}

// The problems of a coding test: problems[] (multi-problem) or the single one.
export function assignmentProblems(assignment) {
  if (!assignment) return []
  if (Array.isArray(assignment.problems) && assignment.problems.length) return assignment.problems
  return assignment.coding ? [assignment.coding] : []
}

function editableProblem(p) {
  return {
    key: nextKey(),
    mode: p.mode || 'dsa',
    title: p.title || '',
    difficulty: p.difficulty || 'medium',
    statement: p.statement || '',
    function_name: p.function_name || 'solution',
    starter_code: p.starter_code || '',
    starter_files: Object.entries(p.starter_files || {}).map(([path, content]) => ({
      key: nextKey(), path, content,
    })),
    test_cases: (p.test_cases || []).map((t) => ({
      key: nextKey(), label: t.label || '', inputs: json(t.inputs ?? []), expected: json(t.expected),
    })),
    allowed_resources: p.allowed_resources || [],
  }
}

export function toEditableAssignment(assignment) {
  const a = assignment || {}
  return {
    type: a.type || 'coding',
    summary: a.summary || '',
    problems: assignmentProblems(a).map(editableProblem),
    cognitive: a.cognitive
      ? {
          topic: a.cognitive.topic || '',
          questions: (a.cognitive.questions || []).map((q) => ({
            key: nextKey(),
            prompt: q.prompt || '',
            options: [0, 1, 2, 3].map((i) => (q.options || [])[i] || ''),
            answer: LETTERS.includes(q.answer) ? q.answer : 'A',
            explanation: q.explanation || '',
          })),
        }
      : null,
  }
}

export function blankTestCase() {
  return { key: nextKey(), label: '', inputs: '[]', expected: 'null' }
}

export function blankProblem(mode) {
  return editableProblem({ mode, title: '', statement: '', test_cases: [] })
}

export function blankQuizQuestion() {
  return { key: nextKey(), prompt: '', options: ['', '', '', ''], answer: 'A', explanation: '' }
}

export function moveItem(list, index, delta) {
  const to = index + delta
  if (to < 0 || to >= list.length) return list
  const next = [...list]
  ;[next[index], next[to]] = [next[to], next[index]]
  return next
}

// Editor state -> the PUT body, or { errors } HR must fix first.
export function toApiAssignment(edit) {
  const errors = []
  if (edit.type === 'coding') {
    const problems = edit.problems.map((p, i) => {
      const test_cases = p.test_cases.map((t, j) => {
        let inputs = []
        let expected = null
        try {
          inputs = JSON.parse(t.inputs)
          if (!Array.isArray(inputs)) errors.push(`Problem ${i + 1}, test ${j + 1}: inputs must be a JSON array (one entry per argument)`)
        } catch {
          errors.push(`Problem ${i + 1}, test ${j + 1}: inputs are not valid JSON`)
        }
        try {
          expected = JSON.parse(t.expected)
        } catch {
          errors.push(`Problem ${i + 1}, test ${j + 1}: the expected value is not valid JSON`)
        }
        return { label: t.label.trim(), inputs, expected }
      })
      const starter_files = {}
      for (const f of p.starter_files) {
        const path = f.path.trim()
        if (!path) continue
        if (starter_files[path] !== undefined) errors.push(`Problem ${i + 1}: file ${path} appears twice`)
        starter_files[path] = f.content
      }
      return {
        mode: p.mode,
        title: p.title,
        difficulty: p.difficulty,
        statement: p.statement,
        function_name: p.function_name,
        starter_code: p.starter_code,
        starter_files,
        test_cases,
        allowed_resources: p.allowed_resources,
      }
    })
    return { errors, body: { type: 'coding', summary: edit.summary, problems } }
  }
  const cognitive = edit.cognitive || { topic: '', questions: [] }
  return {
    errors,
    body: {
      type: 'cognitive',
      summary: edit.summary,
      cognitive: {
        topic: cognitive.topic,
        questions: cognitive.questions.map((q) => ({
          prompt: q.prompt,
          options: q.options,
          answer: q.answer,
          explanation: q.explanation || null,
        })),
      },
    },
  }
}
