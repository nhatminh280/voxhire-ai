import { useState } from 'react'
import {
  DURATIONS,
  FOCUS_OPTIONS,
  MAX_FOCUS_AREAS,
  MAX_MUST_ASK,
  PRESETS,
  QA_COUNTS,
} from '../constants/interview.js'
import { cleanList, matchingPreset, toggleFocus } from '../utils/interviewConfig.js'

// HR's interview checklist on the create form (issue 4A). Controlled: the
// parent owns `value` (constants/interview.js DEFAULT_CONFIG shape) and gets
// every change through `onChange`. The planning service enforces each choice
// in code, so what is ticked here is what the plan will contain.
export default function InterviewChecklist({ value, onChange }) {
  const [customFocus, setCustomFocus] = useState('')
  const active = matchingPreset(value, PRESETS)
  const focus = value.focusAreas || []
  const mustAsk = value.mustAsk || []
  const focusFull = cleanList(focus).length >= MAX_FOCUS_AREAS
  const isOn = (area) => focus.some((a) => a.toLowerCase() === area.toLowerCase())
  const customAreas = focus.filter(
    (a) => !FOCUS_OPTIONS.some((o) => o.toLowerCase() === a.toLowerCase()),
  )

  const set = (key) => (e) => onChange({ ...value, [key]: e.target.value })
  const setFlag = (key) => (e) => onChange({ ...value, [key]: e.target.checked })

  function addCustomFocus() {
    const area = customFocus.trim()
    if (!area || isOn(area) || focusFull) return
    onChange(toggleFocus(value, area))
    setCustomFocus('')
  }

  function setQuestion(i, text) {
    onChange({ ...value, mustAsk: mustAsk.map((q, j) => (j === i ? text : q)) })
  }

  return (
    <fieldset className="checklist">
      <legend>Customize the interview</legend>
      <p className="hint">
        Optional. Every choice here is binding on the generated plan; leave it
        on Standard to let VoxHire decide.
      </p>

      <div className="checklist__presets" role="group" aria-label="Presets">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            className={`chip-toggle${active?.id === p.id ? ' is-on' : ''}`}
            aria-pressed={active?.id === p.id}
            onClick={() => onChange(p.config)}
          >
            {p.label}
          </button>
        ))}
        {!active && <span className="hint">Custom</span>}
      </div>

      <div className="grid-2">
        <div className="field">
          <label htmlFor="cfg-duration">Duration</label>
          <select
            id="cfg-duration"
            className="select"
            value={value.duration}
            onChange={set('duration')}
          >
            <option value="auto">Automatic (by seniority)</option>
            {DURATIONS.map((d) => (
              <option key={d} value={d}>
                {d} minutes
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="cfg-qa">Core Q&amp;A questions</label>
          <select
            id="cfg-qa"
            className="select"
            value={value.qaQuestions}
            onChange={set('qaQuestions')}
          >
            <option value="auto">Automatic</option>
            {QA_COUNTS.map((n) => (
              <option key={n} value={n}>
                {n} questions
              </option>
            ))}
          </select>
          <span className="hint">Must-ask questions come on top.</span>
        </div>
      </div>

      <div className="field">
        <span className="checklist__label">Sections</span>
        <div className="checklist__row">
          <label className="check">
            <input
              type="checkbox"
              checked={value.includeIntro}
              onChange={setFlag('includeIntro')}
            />
            Opening questions
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={value.includeWrapup}
              onChange={setFlag('includeWrapup')}
            />
            Wrap-up (candidate&apos;s questions)
          </label>
        </div>
        <span className="hint">
          The core Q&amp;A and the coding task are always included.
        </span>
      </div>

      <div className="field">
        <span className="checklist__label">
          Focus areas{' '}
          <span className="hint">
            ({cleanList(focus).length}/{MAX_FOCUS_AREAS}) — each one is scored
            in the report
          </span>
        </span>
        <div className="checklist__row">
          {[...FOCUS_OPTIONS, ...customAreas].map((area) => (
            <button
              key={area}
              type="button"
              className={`chip-toggle${isOn(area) ? ' is-on' : ''}`}
              aria-pressed={isOn(area)}
              disabled={!isOn(area) && focusFull}
              onClick={() => onChange(toggleFocus(value, area))}
            >
              {area}
            </button>
          ))}
        </div>
        <div className="checklist__add">
          <input
            className="input"
            placeholder="Another focus area, e.g. Kafka"
            maxLength={80}
            value={customFocus}
            disabled={focusFull}
            onChange={(e) => setCustomFocus(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                addCustomFocus()
              }
            }}
          />
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            disabled={!customFocus.trim() || focusFull}
            onClick={addCustomFocus}
          >
            Add
          </button>
        </div>
      </div>

      <div className="field">
        <span className="checklist__label">
          Must-ask questions{' '}
          <span className="hint">
            ({mustAsk.length}/{MAX_MUST_ASK}) — asked word for word, in order
          </span>
        </span>
        {mustAsk.map((q, i) => (
          <div className="checklist__add" key={i}>
            <input
              className="input"
              placeholder="e.g. Why are you leaving your current role?"
              maxLength={300}
              value={q}
              onChange={(e) => setQuestion(i, e.target.value)}
            />
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              aria-label={`Remove question ${i + 1}`}
              onClick={() =>
                onChange({ ...value, mustAsk: mustAsk.filter((_, j) => j !== i) })
              }
            >
              Remove
            </button>
          </div>
        ))}
        {mustAsk.length < MAX_MUST_ASK && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => onChange({ ...value, mustAsk: [...mustAsk, ''] })}
          >
            + Add a question
          </button>
        )}
      </div>
    </fieldset>
  )
}
