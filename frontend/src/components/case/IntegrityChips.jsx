import { countChips } from '@/utils/caseSetup.js'

// How often each integrity signal fired in one phase (SOW-13 §5.3), plus
// what the browser could not check. Recorded for HR's review only: a signal
// never ends or pauses a session.
export default function IntegrityChips({ integrity }) {
  const chips = countChips(integrity?.counts)
  const unsupported = integrity?.unsupported ?? []
  return (
    <div className="cs-integrity">
      {chips.length ? (
        <div className="cs-chips">
          {chips.map((c) => (
            <span key={c.kind} className="cs-chip" title={c.kind}>
              {c.label} <b>{c.n}</b>
            </span>
          ))}
        </div>
      ) : (
        <span className="cs-chip cs-chip--clean">No integrity events</span>
      )}
      {unsupported.length > 0 && (
        <div className="report-muted">Not checked: {unsupported.join(', ')}</div>
      )}
    </div>
  )
}
