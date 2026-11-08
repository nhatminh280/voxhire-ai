import { useState } from 'react'
import { Spinner } from './icons.jsx'
import {
  LETTERS,
  MAX_PROBLEMS,
  MAX_QUIZ_QUESTIONS,
  blankProblem,
  blankQuizQuestion,
  blankTestCase,
  moveItem,
  toApiAssignment,
  toEditableAssignment,
} from '../utils/assignmentEdit.js'

// HR edits the whole drafted test before approving it. Coding: every
// problem's title, difficulty, statement, function name, starter code /
// files and test cases (inputs = JSON array, one entry per argument;
// expected = any JSON). Cognitive: every question, its four options and the
// correct letter. The task type (DSA / project / quiz) stays — regenerate to
// change it. onSave(body) persists; a server refusal shows its reason.
export default function AssignmentEditor({ assignment, onSave, onCancel }) {
  const [edit, setEdit] = useState(() => toEditableAssignment(assignment))
  const [saving, setSaving] = useState(false)
  const [errors, setErrors] = useState([])

  const setProblem = (i, patch) => setEdit((e) => ({
    ...e, problems: e.problems.map((p, k) => (k === i ? { ...p, ...patch } : p)),
  }))
  const setCase = (i, j, patch) => setProblem(i, {
    test_cases: edit.problems[i].test_cases.map((t, k) => (k === j ? { ...t, ...patch } : t)),
  })
  const setFile = (i, j, patch) => setProblem(i, {
    starter_files: edit.problems[i].starter_files.map((f, k) => (k === j ? { ...f, ...patch } : f)),
  })
  const setQuestion = (i, patch) => setEdit((e) => ({
    ...e,
    cognitive: {
      ...e.cognitive,
      questions: e.cognitive.questions.map((q, k) => (k === i ? { ...q, ...patch } : q)),
    },
  }))

  async function save() {
    const { errors: local, body } = toApiAssignment(edit)
    setErrors(local)
    if (local.length || saving) return
    setSaving(true)
    try {
      await onSave(body)
    } catch (e) {
      setErrors([e.message])
      setSaving(false)
    }
  }

  const mode = edit.problems[0]?.mode || 'dsa'

  return (
    <div className="ae">
      <label className="ae__field">
        <span className="ae__label">Summary (shown to HR and the report)</span>
        <input className="input" value={edit.summary} onChange={(e) => setEdit({ ...edit, summary: e.target.value })} />
      </label>

      {edit.type === 'coding' && edit.problems.map((p, i) => (
        <fieldset key={p.key} className="ae__problem" disabled={saving}>
          <legend>
            Problem {i + 1} · {p.mode === 'project' ? 'Project' : 'DSA'}
            <span className="ae__tools">
              <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, problems: moveItem(edit.problems, i, -1) })} disabled={i === 0}>↑</button>
              <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, problems: moveItem(edit.problems, i, 1) })} disabled={i === edit.problems.length - 1}>↓</button>
              <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, problems: edit.problems.filter((_, k) => k !== i) })} disabled={edit.problems.length === 1}>Remove</button>
            </span>
          </legend>
          <div className="ae__row">
            <label className="ae__field ae__grow">
              <span className="ae__label">Title</span>
              <input className="input" value={p.title} onChange={(e) => setProblem(i, { title: e.target.value })} />
            </label>
            <label className="ae__field">
              <span className="ae__label">Difficulty</span>
              <select className="select" value={p.difficulty} onChange={(e) => setProblem(i, { difficulty: e.target.value })}>
                {['easy', 'medium', 'hard'].map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
          </div>
          <label className="ae__field">
            <span className="ae__label">Statement (markdown, shown to the candidate)</span>
            <textarea className="ae__text ae__text--tall" value={p.statement} onChange={(e) => setProblem(i, { statement: e.target.value })} />
          </label>
          {p.mode === 'dsa' ? (
            <>
              <label className="ae__field">
                <span className="ae__label">Function name (graded by the test cases)</span>
                <input className="input" value={p.function_name} onChange={(e) => setProblem(i, { function_name: e.target.value })} />
              </label>
              <label className="ae__field">
                <span className="ae__label">Starter code</span>
                <textarea className="ae__text ae__code" value={p.starter_code} onChange={(e) => setProblem(i, { starter_code: e.target.value })} />
              </label>
            </>
          ) : (
            <div className="ae__field">
              <span className="ae__label">Starter files</span>
              {p.starter_files.map((f, j) => (
                <div key={f.key} className="ae__file">
                  <div className="ae__row">
                    <input className="input ae__grow" value={f.path} placeholder="App.js" onChange={(e) => setFile(i, j, { path: e.target.value })} />
                    <button type="button" className="btn btn--ghost btn--xs" onClick={() => setProblem(i, { starter_files: p.starter_files.filter((_, k) => k !== j) })}>Remove</button>
                  </div>
                  <textarea className="ae__text ae__code" value={f.content} onChange={(e) => setFile(i, j, { content: e.target.value })} />
                </div>
              ))}
              <button type="button" className="btn btn--ghost btn--xs" onClick={() => setProblem(i, { starter_files: [...p.starter_files, { key: `f${Date.now()}`, path: '', content: '' }] })}>+ Add a file</button>
            </div>
          )}
          <div className="ae__field">
            <span className="ae__label">
              Test cases — inputs: a JSON array, one entry per argument (e.g. <code>[[2,7,11], 9]</code>); expected: any JSON
            </span>
            {p.test_cases.map((t, j) => (
              <div key={t.key} className="ae__case">
                <input className="input" value={t.label} placeholder="label" onChange={(e) => setCase(i, j, { label: e.target.value })} />
                <input className="input ae__mono" value={t.inputs} placeholder="[...]" onChange={(e) => setCase(i, j, { inputs: e.target.value })} />
                <input className="input ae__mono" value={t.expected} placeholder="expected" onChange={(e) => setCase(i, j, { expected: e.target.value })} />
                <button type="button" className="btn btn--ghost btn--xs" onClick={() => setProblem(i, { test_cases: p.test_cases.filter((_, k) => k !== j) })}>✕</button>
              </div>
            ))}
            <button type="button" className="btn btn--ghost btn--xs" onClick={() => setProblem(i, { test_cases: [...p.test_cases, blankTestCase()] })}>+ Add a test case</button>
          </div>
        </fieldset>
      ))}
      {edit.type === 'coding' && (
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          onClick={() => setEdit({ ...edit, problems: [...edit.problems, blankProblem(mode)] })}
          disabled={saving || edit.problems.length >= MAX_PROBLEMS}
        >
          + Add a problem ({edit.problems.length}/{MAX_PROBLEMS})
        </button>
      )}

      {edit.type === 'cognitive' && edit.cognitive && (
        <>
          <label className="ae__field">
            <span className="ae__label">Topic</span>
            <input className="input" value={edit.cognitive.topic} onChange={(e) => setEdit({ ...edit, cognitive: { ...edit.cognitive, topic: e.target.value } })} />
          </label>
          {edit.cognitive.questions.map((q, i) => (
            <fieldset key={q.key} className="ae__problem" disabled={saving}>
              <legend>
                Question {i + 1}
                <span className="ae__tools">
                  <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, cognitive: { ...edit.cognitive, questions: moveItem(edit.cognitive.questions, i, -1) } })} disabled={i === 0}>↑</button>
                  <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, cognitive: { ...edit.cognitive, questions: moveItem(edit.cognitive.questions, i, 1) } })} disabled={i === edit.cognitive.questions.length - 1}>↓</button>
                  <button type="button" className="btn btn--ghost btn--xs" onClick={() => setEdit({ ...edit, cognitive: { ...edit.cognitive, questions: edit.cognitive.questions.filter((_, k) => k !== i) } })} disabled={edit.cognitive.questions.length === 1}>Remove</button>
                </span>
              </legend>
              <textarea className="ae__text" value={q.prompt} placeholder="The question" onChange={(e) => setQuestion(i, { prompt: e.target.value })} />
              {q.options.map((opt, j) => (
                <label key={j} className="ae__option">
                  <input
                    type="radio"
                    name={`answer-${q.key}`}
                    checked={q.answer === LETTERS[j]}
                    onChange={() => setQuestion(i, { answer: LETTERS[j] })}
                    title="Correct answer"
                  />
                  <b>{LETTERS[j]}.</b>
                  <input className="input ae__grow" value={opt} onChange={(e) => setQuestion(i, { options: q.options.map((o, k) => (k === j ? e.target.value : o)) })} />
                </label>
              ))}
              <input className="input" value={q.explanation} placeholder="Why this answer (optional, shown after submission)" onChange={(e) => setQuestion(i, { explanation: e.target.value })} />
            </fieldset>
          ))}
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => setEdit({ ...edit, cognitive: { ...edit.cognitive, questions: [...edit.cognitive.questions, blankQuizQuestion()] } })}
            disabled={saving || edit.cognitive.questions.length >= MAX_QUIZ_QUESTIONS}
          >
            + Add a question ({edit.cognitive.questions.length}/{MAX_QUIZ_QUESTIONS})
          </button>
        </>
      )}

      {errors.length > 0 && (
        <ul className="ae__errors">{errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
      )}
      <div className="review-actions">
        <button type="button" className="btn btn--ghost btn--sm" onClick={onCancel} disabled={saving}>Cancel</button>
        <button type="button" className="btn btn--primary btn--sm" onClick={save} disabled={saving}>
          {saving ? <Spinner size={14} /> : null} Save test
        </button>
      </div>
    </div>
  )
}
