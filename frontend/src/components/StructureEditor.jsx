import { FOCUS_OPTIONS, MAX_FOCUS_AREAS } from '../constants/interview.js'
import { MAX_FACTS, MAX_HR_QUESTIONS, PARTS } from '../utils/interviewStructure.js'

// The interview structure on the create form: five parts in run order, each
// with a switch. A part switched on opens its inputs; a part switched off is
// simply not in the interview. Controlled: `value` is the form structure
// (utils/interviewStructure.js defaultStructure), `onChange` gets the next one.
function Switch({ on, onChange, label }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      className={`sw${on ? ' sw--on' : ''}`}
      onClick={() => onChange(!on)}
    >
      <span className="sw__knob" />
    </button>
  )
}

function ListInput({ items, onChange, max, placeholder, addLabel }) {
  const list = items.length ? items : []
  return (
    <div className="st-list">
      {list.map((text, i) => (
        <div key={i} className="st-list__row">
          <span className="st-list__num">{i + 1}</span>
          <input
            className="input"
            value={text}
            maxLength={300}
            placeholder={placeholder}
            onChange={(e) => onChange(list.map((t, k) => (k === i ? e.target.value : t)))}
          />
          <button type="button" className="btn btn--ghost btn--xs" onClick={() => onChange(list.filter((_, k) => k !== i))}>
            Remove
          </button>
        </div>
      ))}
      {list.length < max && (
        <button type="button" className="btn btn--ghost btn--xs" onClick={() => onChange([...list, ''])}>
          + {addLabel}
        </button>
      )}
    </div>
  )
}

function NumberField({ label, value, onChange, min, max, hint }) {
  return (
    <label className="st-num">
      <span>{label}</span>
      <input
        className="input"
        type="number"
        min={min}
        max={max}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      {hint && <span className="hint">{hint}</span>}
    </label>
  )
}

export default function StructureEditor({ value, onChange, focusAreas, onFocusChange }) {
  const setPart = (key, patch) => onChange({ ...value, [key]: { ...value[key], ...patch } })
  const focusOn = (area) => focusAreas.some((a) => a.toLowerCase() === area.toLowerCase())
  const toggleFocus = (area) => onFocusChange(
    focusOn(area)
      ? focusAreas.filter((a) => a.toLowerCase() !== area.toLowerCase())
      : focusAreas.length >= MAX_FOCUS_AREAS ? focusAreas : [...focusAreas, area],
  )

  return (
    <fieldset className="st">
      <legend>Interview structure</legend>
      <p className="hint">
        Switch on the parts this interview has. They run in this order. Your own questions are
        asked word for word, before the ones the AI adds.
      </p>
      {PARTS.map((part, index) => {
        const s = value[part.key]
        return (
          <section key={part.key} className={`st-part${s.enabled ? ' st-part--on' : ''}`}>
            <header className="st-part__head">
              <span className="st-part__step">{index + 1}</span>
              <div className="st-part__name">
                <strong>{part.title}</strong>
                <span className="hint">{part.subtitle}</span>
              </div>
              <Switch on={s.enabled} label={`Include ${part.title}`} onChange={(on) => setPart(part.key, { enabled: on })} />
            </header>

            {s.enabled && (
              <div className="st-part__body">
                {part.kind === 'spoken' && (
                  <>
                    <div className="st-row">
                      <NumberField label="Minutes" value={s.minutes} min={1} max={60} onChange={(v) => setPart(part.key, { minutes: v })} />
                      <NumberField
                        label="AI adds"
                        value={s.aiQuestions}
                        min={0}
                        max={10}
                        hint="questions (0 = only yours)"
                        onChange={(v) => setPart(part.key, { aiQuestions: v })}
                      />
                    </div>
                    <span className="st-label">Your questions (optional, max {MAX_HR_QUESTIONS})</span>
                    <ListInput
                      items={s.questions}
                      max={MAX_HR_QUESTIONS}
                      placeholder="A question the interviewer must ask"
                      addLabel="Add a question"
                      onChange={(questions) => setPart(part.key, { questions })}
                    />
                    {part.key === 'technical' && (
                      <>
                        <span className="st-label">Focus areas (optional, max {MAX_FOCUS_AREAS})</span>
                        <div className="checklist__row">
                          {FOCUS_OPTIONS.map((area) => (
                            <button
                              key={area}
                              type="button"
                              className={`chip-toggle${focusOn(area) ? ' is-on' : ''}`}
                              aria-pressed={focusOn(area)}
                              onClick={() => toggleFocus(area)}
                            >
                              {area}
                            </button>
                          ))}
                        </div>
                      </>
                    )}
                  </>
                )}

                {part.kind === 'closing' && (
                  <>
                    <NumberField label="Minutes" value={s.minutes} min={1} max={30} onChange={(v) => setPart(part.key, { minutes: v })} />
                    <span className="st-label">
                      What the AI may tell the candidate (company, team, process…). Anything else: “HR will follow up”.
                    </span>
                    <ListInput
                      items={s.facts}
                      max={MAX_FACTS}
                      placeholder="e.g. Hybrid: 3 days a week in the Hanoi office"
                      addLabel="Add a fact"
                      onChange={(facts) => setPart(part.key, { facts })}
                    />
                  </>
                )}

                {part.kind === 'test' && (
                  <>
                    <div className="st-row">
                      <label className="st-num">
                        <span>Type</span>
                        <select className="select" value={s.kind} onChange={(e) => setPart(part.key, { kind: e.target.value })}>
                          <option value="auto">Automatic (from the JD)</option>
                          <option value="coding">Coding task</option>
                          <option value="cognitive">Multiple-choice quiz</option>
                        </select>
                      </label>
                      {s.kind !== 'cognitive' && (
                        <label className="st-num">
                          <span>Coding type</span>
                          <select className="select" value={s.codingMode} onChange={(e) => setPart(part.key, { codingMode: e.target.value })}>
                            <option value="auto">Automatic (level + role)</option>
                            <option value="dsa">Algorithms (DSA)</option>
                            <option value="project">Project (AI assistant on)</option>
                          </select>
                        </label>
                      )}
                    </div>
                    <div className="st-row">
                      <NumberField
                        label={s.kind === 'cognitive' ? 'Questions' : 'Problems'}
                        value={s.count}
                        min={s.kind === 'cognitive' ? 3 : 1}
                        max={s.kind === 'cognitive' ? 30 : s.codingMode === 'project' ? 2 : 5}
                        hint="empty = by level"
                        onChange={(v) => setPart(part.key, { count: v })}
                      />
                      <label className="st-num">
                        <span>Difficulty</span>
                        <select className="select" value={s.difficulty} onChange={(e) => setPart(part.key, { difficulty: e.target.value })}>
                          <option value="auto">By level</option>
                          <option value="easy">Easy</option>
                          <option value="medium">Medium</option>
                          <option value="hard">Hard</option>
                        </select>
                      </label>
                      <NumberField label="Minutes" value={s.minutes} min={5} max={120} onChange={(v) => setPart(part.key, { minutes: v })} />
                    </div>
                    <span className="hint">You read and can edit every problem / question before approving.</span>
                  </>
                )}
              </div>
            )}
          </section>
        )
      })}
    </fieldset>
  )
}
