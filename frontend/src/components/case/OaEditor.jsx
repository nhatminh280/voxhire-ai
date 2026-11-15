import { useEffect, useState } from 'react'
import { Spinner } from '@/components/icons.jsx'
import { listProblems } from '@/api/caseSetup.js'
import {
  OA_PARTS, errorText, isPicked, itemMeta, oaTotalMinutes, parseRef, quizText, toggleRef,
} from '@/utils/caseSetup.js'

// Phase 1 content (SOW-13 B4): quiz items and coding problems picked from
// the bank, with minutes for each part. Controlled: `value` is
// {quiz: {minutes, refs}, coding: {minutes, refs}} (utils parseOaStructure).
export default function OaEditor({ value, onChange, locked }) {
  const [bank, setBank] = useState(null) // {quiz: [...], coding: [...]}
  const [error, setError] = useState(null)

  useEffect(() => {
    let alive = true
    Promise.all(OA_PARTS.map((part) => listProblems(part.bankKind)))
      .then((lists) => {
        if (alive) setBank(Object.fromEntries(OA_PARTS.map((part, i) => [part.id, lists[i]])))
      })
      .catch((e) => { if (alive) setError(errorText(e, 'The problem bank')) })
    return () => { alive = false }
  }, [])

  const total = oaTotalMinutes(value)
  return (
    <div className="cs-oa">
      {error && <div className="cs-error">{error}</div>}
      {!bank && !error && <div className="report-muted"><Spinner size={14} /> Loading the bank…</div>}
      {bank && OA_PARTS.map((part) => (
        <OaPart
          key={part.id}
          part={part}
          items={bank[part.id]}
          value={value[part.id]}
          locked={locked}
          onChange={(next) => onChange({ ...value, [part.id]: next })}
        />
      ))}
      <div className="report-muted">Total test time: {total ? `${total} min` : '—'}</div>
    </div>
  )
}

function OaPart({ part, items, value, locked, onChange }) {
  const known = new Set(items.map((item) => String(item.id)))
  // Saved refs the bank list no longer shows (another kind, or gone).
  const unknown = value.refs.filter((ref) => !known.has(parseRef(ref).id))
  const shown = locked ? items.filter((item) => isPicked(value.refs, item)) : items
  const quiz = part.kind === 'quiz'

  return (
    <div className="cs-part">
      <div className="cs-block__head">
        <h4>{part.title} <span className="report-muted">· {value.refs.length} selected</span></h4>
        <label className="cs-inline">
          Minutes
          <input
            className="input cs-minutes"
            type="number"
            min={1}
            max={240}
            value={value.minutes}
            disabled={locked}
            onChange={(e) => onChange({ ...value, minutes: e.target.value })}
          />
        </label>
      </div>
      {shown.length === 0 && unknown.length === 0 && (
        <div className="report-muted">
          {locked ? `No ${part.title.toLowerCase()} part.` : `The bank has no ${quiz ? 'quiz items' : 'coding problems'} yet.`}
        </div>
      )}
      <div className="cs-picklist">
        {shown.map((item) => {
          const on = isPicked(value.refs, item)
          return (
            <label key={item.id} className={`cs-pick${on ? ' is-on' : ''}`}>
              <input
                type="checkbox"
                checked={on}
                disabled={locked}
                onChange={() => onChange({ ...value, refs: toggleRef(value.refs, item) })}
              />
              <span className="cs-pick__text">{quiz ? quizText(item) : item.title}</span>
              <span className="cs-pick__meta">{itemMeta(item)}</span>
            </label>
          )
        })}
        {unknown.map((ref) => (
          <label key={ref} className="cs-pick is-on">
            <input
              type="checkbox"
              checked
              disabled={locked}
              onChange={() => onChange({ ...value, refs: value.refs.filter((r) => r !== ref) })}
            />
            <span className="cs-pick__text report-muted">Item {ref} (not in the bank list)</span>
          </label>
        ))}
      </div>
    </div>
  )
}
