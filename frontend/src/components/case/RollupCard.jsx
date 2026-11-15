import { useState } from 'react'
import { Icon, Spinner } from '@/components/icons.jsx'
import Markdown from '@/components/Markdown.jsx'
import { generateRollup } from '@/api/caseSetup.js'
import { asText, errorText, finalDecision } from '@/utils/caseSetup.js'

// The AI summary over all three phases (SOW-13 B10, §5.5): summary,
// recommendation, risks and an integrity overview. HR (re)generates it;
// `onGenerated` gets the POST answer.
export default function RollupCard({ caseId, rollup, onGenerated }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  async function generate() {
    setBusy(true)
    setError(null)
    try {
      onGenerated(await generateRollup(caseId))
    } catch (e) {
      setError(errorText(e, 'The AI summary'))
    } finally {
      setBusy(false)
    }
  }

  const recommendation = rollup?.recommendation
  const risks = Array.isArray(rollup?.risks) ? rollup.risks : []
  return (
    <section className="card fr-section" id="summary">
      <div className="cs-block__head">
        <h2>AI summary</h2>
        <button type="button" className="btn btn--ghost btn--sm" disabled={busy} onClick={generate}>
          {busy ? <Spinner size={14} /> : <Icon name="spark" size={14} />}
          {busy ? 'Generating…' : rollup ? 'Refresh AI summary' : 'Generate AI summary'}
        </button>
      </div>
      {rollup ? (
        <>
          {recommendation && (
            <div className="cs-score">
              <span className="cs-label">Recommendation</span>
              <b className="cs-strong">{finalDecision(recommendation)?.label ?? asText(recommendation)}</b>
            </div>
          )}
          {rollup.summary && <Markdown>{asText(rollup.summary)}</Markdown>}
          {risks.length > 0 && (
            <div>
              <div className="cs-label">Risks</div>
              <ul className="fr-list">{risks.map((r, i) => <li key={i}>{asText(r)}</li>)}</ul>
            </div>
          )}
          {rollup.integrity_overview && (
            <div>
              <div className="cs-label">Integrity overview</div>
              <p className="cs-summary">{asText(rollup.integrity_overview)}</p>
            </div>
          )}
        </>
      ) : (
        <div className="report-muted">No AI summary yet — generate one once the phases have run.</div>
      )}
      {error && <div className="cs-error">{error}</div>}
    </section>
  )
}
