import { useState } from 'react'
import { Spinner } from './icons.jsx'
import { KIND_META } from '../constants/phases.js'
import {
  MAX_EDITED_QUESTIONS,
  MAX_QUESTION_LENGTH,
  blankQuestion,
  editProblems,
  isDirty,
  moveItem,
  toApiEdit,
  toEditable,
} from '../utils/planEdit.js'

// HR hand edit of a draft's question set on the plan review page (issue 4B).
// Questions inside the existing phases can be rewritten, added, removed and
// reordered; must-ask questions from the create-form checklist stay locked
// (the backend keeps them regardless). `onSave(body)` gets the PUT body and
// resolves once saved; a rejection's message is shown here.
export default function PlanQuestionEditor({ plan, language, onSave, onCancel }) {
  const [phases, setPhases] = useState(() => toEditable(plan))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const problems = editProblems(phases)
  const dirty = isDirty(plan, phases)

  function setQuestions(i, update) {
    setPhases((ps) =>
      ps.map((p, j) => (j === i ? { ...p, questions: update(p.questions) } : p)),
    )
  }

  async function handleSave() {
    if (saving || problems.length || !dirty) return
    setSaving(true)
    setError(null)
    try {
      await onSave(toApiEdit(phases))
    } catch (err) {
      setError(err.message)
      setSaving(false)
    }
  }

  return (
    <div className="q-editor">
      <p className="hint">
        Rewrite, add, remove or reorder questions inside each phase. Must-ask
        questions from the checklist stay locked at the top. Nothing is saved
        until you press Save.
        {language === 'vi' &&
          ' In Vietnamese sessions the Q&A questions are asked first, word for word; the opening, coding and closing parts follow the Vietnamese interviewer\'s own flow.'}
      </p>
      {phases.map((phase, i) => {
        const meta = KIND_META[phase.kind] || { label: phase.kind, color: '#9ca3af' }
        const full = phase.questions.length >= MAX_EDITED_QUESTIONS
        return (
          <div className="phase" key={phase.id}>
            <div className="phase__head phase__head--static">
              <span
                className="phase-kind"
                style={{ color: meta.color, borderColor: meta.color }}
              >
                {meta.label}
              </span>
              <span className="phase__title">{phase.title}</span>
              <span className="phase__count">
                {phase.locked.length + phase.questions.length} questions
              </span>
            </div>
            <div className="phase__body">
              {phase.locked.map((q) => (
                <div className="phase-q" key={q.id}>
                  <div className="phase-q__text">{q.text}</div>
                  <div className="phase-q__meta">
                    <span className="phase-q__chip phase-q__chip--must">
                      Must-ask
                    </span>
                    <span>Locked — change it on the create form</span>
                  </div>
                </div>
              ))}
              {phase.questions.map((q, k) => (
                <div className="q-editor__row" key={q.key}>
                  <textarea
                    className="input q-editor__text"
                    rows={2}
                    maxLength={MAX_QUESTION_LENGTH}
                    placeholder="Write the question as the interviewer should ask it"
                    aria-label={`${phase.title} question ${phase.locked.length + k + 1}`}
                    value={q.text}
                    disabled={saving}
                    onChange={(e) => {
                      const text = e.target.value
                      setQuestions(i, (qs) =>
                        qs.map((x, j) => (j === k ? { ...x, text } : x)),
                      )
                    }}
                  />
                  <div className="q-editor__tools">
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      aria-label="Move up"
                      disabled={saving || k === 0}
                      onClick={() => setQuestions(i, (qs) => moveItem(qs, k, -1))}
                    >
                      ↑
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      aria-label="Move down"
                      disabled={saving || k === phase.questions.length - 1}
                      onClick={() => setQuestions(i, (qs) => moveItem(qs, k, 1))}
                    >
                      ↓
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      disabled={saving}
                      onClick={() =>
                        setQuestions(i, (qs) => qs.filter((_, j) => j !== k))
                      }
                    >
                      Remove
                    </button>
                  </div>
                  {q.competency && (
                    <div className="phase-q__meta">
                      <span className="phase-q__chip">{q.competency}</span>
                    </div>
                  )}
                </div>
              ))}
              <button
                type="button"
                className="btn btn--ghost btn--sm q-editor__add"
                disabled={saving || full}
                onClick={() => setQuestions(i, (qs) => [...qs, blankQuestion()])}
              >
                + Add a question
              </button>
            </div>
          </div>
        )
      })}

      {(problems.length > 0 || error) && (
        <ul className="q-editor__problems" role="alert">
          {[...new Set(problems)].map((p) => (
            <li key={p}>{p}</li>
          ))}
          {error && <li>{error}</li>}
        </ul>
      )}

      <div className="review-actions">
        <button
          type="button"
          className="btn btn--ghost"
          onClick={onCancel}
          disabled={saving}
        >
          Cancel
        </button>
        <button
          type="button"
          className="btn btn--primary"
          onClick={handleSave}
          disabled={saving || problems.length > 0 || !dirty}
        >
          {saving && <Spinner size={16} />}
          Save questions
        </button>
      </div>
    </div>
  )
}
