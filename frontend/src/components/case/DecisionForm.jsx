import { useState } from 'react'
import { saveFinalDecision } from '@/api/caseSetup.js'
import { FINAL_DECISIONS, errorText, finalDecision, formatWhen } from '@/utils/caseSetup.js'

// HR's final call on the case (SOW-13 B10): Hire / Reject / Hold and a note.
// `onSaved` gets {final_decision, final_note, decided_at}.
export default function DecisionForm({ caseId, caseInfo, onSaved }) {
  const [decision, setDecision] = useState(caseInfo.final_decision ?? null)
  const [note, setNote] = useState(caseInfo.final_note ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  async function save(e) {
    e.preventDefault()
    if (!decision) {
      setError('Choose Hire, Reject or Hold.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      onSaved(await saveFinalDecision(caseId, { decision, note: note.trim() }))
    } catch (err) {
      setError(errorText(err, 'Saving the decision'))
    } finally {
      setBusy(false)
    }
  }

  const saved = finalDecision(caseInfo.final_decision)
  return (
    <form className="card fr-section" id="decision" onSubmit={save}>
      <div className="cs-block__head">
        <h2>Final decision</h2>
        {saved && (
          <span className={`badge badge--${saved.tone}`}>
            {saved.done}{caseInfo.decided_at ? ` · ${formatWhen(caseInfo.decided_at)}` : ''}
          </span>
        )}
      </div>
      <div className="cs-seg" role="group" aria-label="Final decision">
        {FINAL_DECISIONS.map((d) => (
          <button
            key={d.id}
            type="button"
            className={decision === d.id ? 'is-on' : ''}
            aria-pressed={decision === d.id}
            onClick={() => setDecision(d.id)}
          >
            {d.label}
          </button>
        ))}
      </div>
      <label className="cs-label" htmlFor="final-note">Note</label>
      <textarea
        id="final-note"
        className="textarea"
        value={note}
        maxLength={5000}
        placeholder="Why this decision…"
        onChange={(e) => setNote(e.target.value)}
      />
      <div className="cs-actions">
        <button className="btn btn--primary btn--sm" disabled={busy}>{busy ? 'Saving…' : 'Save decision'}</button>
        {error && <span className="cs-error">{error}</span>}
      </div>
    </form>
  )
}
