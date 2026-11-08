import { useState } from 'react'
import { Spinner } from './icons.jsx'

const FIELDS = [
  ['interview_brief', 'Interview brief', 'What the AI interviewer is told about the role, the candidate and how to run the session.'],
  ['evaluation_brief', 'Evaluation brief', 'The rubric the Inspector scores the candidate against.'],
  ['assignment_brief', 'Assignment brief', 'What the test should cover (used when the test is regenerated).'],
]

// HR rewrites the interview script (the three briefs, markdown) by hand.
export default function BriefsEditor({ plan, onSave, onCancel }) {
  const [values, setValues] = useState(() => Object.fromEntries(
    FIELDS.map(([key]) => [key, plan?.[key] || '']),
  ))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const empty = FIELDS.filter(([key]) => !values[key].trim()).map(([, label]) => label)

  async function save() {
    if (empty.length || saving) return
    setSaving(true)
    setError('')
    try {
      await onSave(values)
    } catch (e) {
      setError(e.message)
      setSaving(false)
    }
  }

  return (
    <div className="be">
      {FIELDS.map(([key, label, hint]) => (
        <label key={key} className="be__field">
          <span className="be__label">{label}</span>
          <span className="hint">{hint}</span>
          <textarea
            className="be__text"
            value={values[key]}
            onChange={(e) => setValues((v) => ({ ...v, [key]: e.target.value }))}
            disabled={saving}
          />
        </label>
      ))}
      {empty.length > 0 && <p className="be__err">Not empty: {empty.join(', ')}</p>}
      {error && <p className="be__err">{error}</p>}
      <div className="review-actions">
        <button type="button" className="btn btn--ghost btn--sm" onClick={onCancel} disabled={saving}>Cancel</button>
        <button type="button" className="btn btn--primary btn--sm" onClick={save} disabled={saving || empty.length > 0}>
          {saving ? <Spinner size={14} /> : null} Save script
        </button>
      </div>
    </div>
  )
}
