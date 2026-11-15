import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Icon } from '@/components/icons.jsx'
import IntegrityChips from '@/components/case/IntegrityChips.jsx'
import { saveEvaluation } from '@/api/caseSetup.js'
import {
  HR_DECISIONS, errorText, formatWhen, hrDecision, phaseTitle, scoreLabel, verdict,
} from '@/utils/caseSetup.js'

// After a phase (SOW-13 B8): the AI's score, verdict and summary, the
// integrity counts, and HR's evaluation with Pass / Fail / Hold. A pass
// offers to schedule the next phase.
export default function ResultsCard({ caseId, phase, onSaved, onScheduleNext }) {
  const session = phase.session
  const report = phase.report
  const decision = hrDecision(phase.hr?.decision)
  const aiVerdict = verdict(report?.verdict_hint)
  const [text, setText] = useState(phase.hr?.evaluation ?? '')
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)

  // label: which button shows "Saving…" (a decision id, or 'note').
  async function save(nextDecision, label) {
    setBusy(label)
    setError(null)
    try {
      await saveEvaluation(session.id, { text: text.trim(), decision: nextDecision })
      onSaved()
    } catch (e) {
      setError(errorText(e, 'Saving the evaluation'))
    } finally {
      setBusy(null)
    }
  }

  const next = phase.phase + 1
  return (
    <div className="cs-results">
      <div className="cs-block__head">
        <h3>Results</h3>
        <Link className="report-link" to={{ pathname: `/interviews/${caseId}/report`, hash: `#phase-${phase.phase}` }}>
          Open in final report <Icon name="arrow" size={13} />
        </Link>
      </div>

      {report ? (
        <div className="cs-ai">
          <div className="cs-score">
            <span className="cs-score__value">{scoreLabel(report) ?? '—'}</span>
            {aiVerdict && <span className={`badge badge--${aiVerdict.tone}`}>AI verdict: {aiVerdict.label}</span>}
          </div>
          {report.summary && <p className="cs-summary">{report.summary}</p>}
        </div>
      ) : (
        <div className="report-muted">
          {session.status === 'evaluating' ? 'The AI report is being generated…' : 'No AI report for this phase.'}
        </div>
      )}

      <IntegrityChips integrity={phase.integrity} />

      <div className="cs-eval">
        <label className="cs-label" htmlFor={`eval-${session.id}`}>HR evaluation</label>
        <textarea
          id={`eval-${session.id}`}
          className="textarea cs-eval__text"
          value={text}
          maxLength={5000}
          placeholder="Your notes on this phase…"
          onChange={(e) => setText(e.target.value)}
        />
        <div className="cs-actions">
          {HR_DECISIONS.map((d) => (
            <button
              key={d.id}
              type="button"
              className={`btn btn--sm ${d.id === 'fail' ? 'btn--danger' : d.id === 'pass' ? 'btn--primary' : 'btn--ghost'}`}
              disabled={Boolean(busy)}
              onClick={() => save(d.id, d.id)}
            >
              {busy === d.id ? 'Saving…' : d.label}
            </button>
          ))}
          <button type="button" className="btn btn--ghost btn--sm" disabled={Boolean(busy)}
                  onClick={() => save(phase.hr?.decision ?? null, 'note')}>
            {busy === 'note' ? 'Saving…' : 'Save note'}
          </button>
          {decision && (
            <span className={`badge badge--${decision.tone}`}>
              {decision.done}{phase.hr?.evaluated_at ? ` · ${formatWhen(phase.hr.evaluated_at)}` : ''}
            </span>
          )}
        </div>
        {error && <div className="cs-error">{error}</div>}
      </div>

      {decision?.id === 'pass' && next <= 3 && (
        <button type="button" className="btn btn--primary btn--sm cs-next" onClick={() => onScheduleNext(next)}>
          Schedule Phase {next} · {phaseTitle(next)} <Icon name="arrow" size={14} />
        </button>
      )}
    </div>
  )
}
