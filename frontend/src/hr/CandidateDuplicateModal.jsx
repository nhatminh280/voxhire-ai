import { Icon } from '@/components/icons.jsx'
import { createPortal } from 'react-dom'
import { STATUS_MAP } from '@/constants/result.js'
import { decisionLabel, kindLabel, summarizeMatches } from '@/utils/candidateLookup.js'
import { fmtScheduled } from '@/utils/interviews.js'

// "This person was interviewed before" (SOW-13 B1, P11): the earlier cases
// with the same email or phone, company-wide. The HR user's own cases show
// the name and the final decision and open in a new tab; another HR user's
// case shows only its position, date, status and integrity counts. A red
// warning when any of them recorded possible cheating.
const ALERT = {
  padding: '10px 14px',
  borderRadius: 8,
  background: 'rgba(255,80,80,0.1)',
  border: '1px solid rgba(255,80,80,0.45)',
  color: '#ff6b6b',
  fontWeight: 600,
}
const ROW = {
  padding: '10px 12px',
  borderRadius: 8,
  border: '1px solid var(--color-border, rgba(255,255,255,0.12))',
  display: 'flex',
  flexDirection: 'column',
  gap: 4,
}
const TAG = { fontSize: 11, padding: '1px 8px', borderRadius: 999, border: '1px solid currentColor' }

function MatchRow({ match }) {
  const decision = decisionLabel(match.final_decision)
  const kinds = Object.entries(match.integrity?.kinds ?? {})
  const details = [
    match.position || 'No position',
    match.created_at ? fmtScheduled(match.created_at) : null,
    STATUS_MAP[match.status] ?? match.status,
    decision ? `Final decision: ${decision}` : null,
  ].filter(Boolean)
  return (
    <li style={ROW}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
        <strong>{match.mine ? (match.candidate_name || 'Unnamed candidate') : 'Candidate of another HR user'}</strong>
        <span style={{ ...TAG, color: match.mine ? 'var(--color-accent, #7aa2ff)' : 'var(--color-muted, #9aa3b2)' }}>
          {match.mine ? 'Yours' : 'Another HR user’s'}
        </span>
      </div>
      <span className="hint">{details.join(' · ')}</span>
      {kinds.length > 0 ? (
        <span style={{ color: '#ff6b6b', fontSize: 13 }}>
          {kinds.map(([kind, n]) => `${kindLabel(kind)} ×${n}`).join(' · ')}
        </span>
      ) : (
        <span className="hint">No integrity events recorded</span>
      )}
      {match.mine && (
        <a href={`/interviews/${match.interview_id}`} target="_blank" rel="noreferrer" style={{ fontSize: 13 }}>
          Open this case in a new tab
        </a>
      )}
    </li>
  )
}

export default function CandidateDuplicateModal({ result, onContinue, onCancel }) {
  const summary = summarizeMatches(result)
  const matches = result?.matches ?? []
  // Rendered into <body>: a parent with a transform (the page's entry
  // animation) would otherwise pin this fixed overlay to the page, not the screen.
  return createPortal(
    <div className="sched-overlay" role="presentation">
      <div className="sched-modal" role="dialog" aria-modal="true" aria-labelledby="dup-title"
        style={{ padding: 20, gap: 10 }}>
        <h3 id="dup-title">
          <Icon name="user" size={16} /> This candidate was interviewed before
        </h3>
        {summary.flagged && (
          <div style={ALERT} role="alert">
            This candidate was flagged for possible cheating in an earlier interview.
          </div>
        )}
        <p className="hint">
          {summary.total} earlier case{summary.total === 1 ? '' : 's'} with the same email or
          phone{summary.others > 0 ? ` (${summary.others} from another HR user)` : ''}.
        </p>
        {summary.kinds.length > 0 && (
          <p className="hint" style={{ margin: 0 }}>
            Integrity events across them:{' '}
            {summary.kinds.map((k) => `${k.label} ×${k.count}`).join(' · ')}
          </p>
        )}
        <ul style={{ listStyle: 'none', padding: 0, margin: '8px 0', display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 320, overflowY: 'auto' }}>
          {matches.map((m) => <MatchRow key={m.interview_id} match={m} />)}
        </ul>
        <div className="review-actions">
          <button type="button" className="btn btn--ghost" onClick={onCancel}>Cancel</button>
          <button type="button" className="btn btn--primary" onClick={onContinue}>Continue anyway</button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
