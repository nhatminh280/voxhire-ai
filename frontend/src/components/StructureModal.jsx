import { Icon } from './icons.jsx'
import { createPortal } from 'react-dom'
import { structureSummary } from '../utils/interviewStructure.js'

// "This is the interview" — the structure HR built, in run order, before the
// draft is created. Confirm -> pick a slot; Back -> keep editing.
export default function StructureModal({ structure, language, onConfirm, onBack }) {
  const { rows, total, skipped } = structureSummary(structure)
  // Rendered into <body>: a parent with a transform (the page's entry
  // animation) would otherwise pin this fixed overlay to the page, not the screen.
  return createPortal(
    <div className="sched-overlay" role="presentation">
      <div className="sched-modal stm" role="dialog" aria-modal="true" aria-label="Interview structure">
        <h3>
          <Icon name="route" size={16} /> Interview structure
        </h3>
        <p className="hint">
          {language === 'vi' ? 'Vietnamese' : 'English'} session · about {total || '—'} minutes ·{' '}
          {rows.length} part{rows.length > 1 ? 's' : ''}
        </p>
        <ol className="stm__list">
          {rows.map((row) => (
            <li key={row.key} className="stm__item">
              <div className="stm__head">
                <strong>{row.title}</strong>
                <span className="hint">{row.minutes ? `${row.minutes} min` : 'time by level'}</span>
              </div>
              <div className="hint">{row.details.join(' · ')}</div>
              {row.questions.length > 0 && (
                <ul className="stm__qs">
                  {row.questions.map((q) => <li key={q}>{q}</li>)}
                </ul>
              )}
            </li>
          ))}
        </ol>
        {skipped.length > 0 && <p className="hint">Not in this interview: {skipped.join(', ')}.</p>}
        <p className="hint">
          Next: pick a slot. The AI then drafts the questions, the test and the script — you review
          and edit all of it before any link is sent.
        </p>
        <div className="review-actions">
          <button type="button" className="btn btn--ghost" onClick={onBack}>Back to editing</button>
          <button type="button" className="btn btn--primary" onClick={onConfirm}>
            <Icon name="calendar" size={16} /> Looks right — pick a slot
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
