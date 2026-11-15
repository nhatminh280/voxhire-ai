import { useEffect, useState } from 'react'
import { Spinner } from '@/components/icons.jsx'
import { getCaseDetail, getQuestionSet, listQuestionSets, setSessionMode } from '@/api/caseSetup.js'
import {
  QUESTION_TAGS, bankRef, errorText, moveItem, newQuestion, parseRef, planQuestions,
  questionsFromSet,
} from '@/utils/caseSetup.js'

// Row keys for the question list (stable across reorders).
let lastKey = 0
const keyed = (list) => list.map((q) => ({ ...q, key: `q${(lastKey += 1)}` }))

const MODE_HINT = 'AI: the AI greets the candidate, reads your questions and records the answers. '
  + 'Human: an interviewer you invite asks the questions; the AI only listens and writes the transcript.'
const MODE_LOCKED = 'The interviewer can only be changed before the invite is sent.'

// Phase 2 content (SOW-13 B7): who runs it, HR's questions (QA + behavioural,
// one type) and, in AI mode, whether the AI may ask one follow-up per
// question (P5). Controlled: `value` from utils initialScreening, `setValue`
// takes an updater.
export default function ScreeningEditor({
  caseId, sessionId, mode, value, setValue, locked, onModeChanged,
}) {
  const [modeState, setModeState] = useState({ busy: false, error: null })
  const [suggested, setSuggested] = useState([])
  const [bank, setBank] = useState({ open: false, sets: null, pick: '', error: null })
  const savedRef = value.ref

  // The saved question set (the latest version when it was edited since).
  useEffect(() => {
    if (!savedRef) return
    let alive = true
    const { id, version } = parseRef(savedRef)
    getQuestionSet(id)
      .then((set) => {
        if (!alive) return
        const items = questionsFromSet(set)
        setValue((v) => ({
          ...v,
          questions: keyed(items),
          baseline: { ref: set.version === version ? savedRef : bankRef(set), items },
          loading: false,
          note: set.version === version ? null : `Showing version ${set.version}, the latest of the saved question set.`,
        }))
      })
      .catch((e) => {
        if (alive) setValue((v) => ({ ...v, loading: false, note: errorText(e, 'The saved question set') }))
      })
    return () => { alive = false }
  }, [savedRef, setValue])

  // The case plan's questions, for "Use AI-suggested questions".
  useEffect(() => {
    if (locked) return
    let alive = true
    getCaseDetail(caseId)
      .then((detail) => { if (alive) setSuggested(planQuestions(detail?.plan)) })
      .catch(() => { /* no plan: the button stays hidden */ })
    return () => { alive = false }
  }, [caseId, locked])

  const update = (patch) => setValue((v) => ({ ...v, ...patch }))
  const setQuestions = (fn) => setValue((v) => ({ ...v, questions: fn(v.questions) }))

  async function openBank() {
    setBank((b) => ({ ...b, open: true, error: null }))
    if (bank.sets) return
    try {
      const sets = (await listQuestionSets()).filter((s) => (s.type === 'qa' || s.type === 'behavioral') && s.status === 'approved') // drafts are other phases' own sets
      setBank((b) => ({ ...b, sets, pick: sets[0]?.id ?? '' }))
    } catch (e) {
      setBank((b) => ({ ...b, error: errorText(e, 'The question bank') }))
    }
  }

  function addFromBank() {
    const set = bank.sets?.find((s) => s.id === bank.pick)
    if (!set) return
    const items = questionsFromSet(set)
    setValue((v) => ({
      ...v,
      questions: [...v.questions, ...keyed(items)],
      // Loaded into an empty list and left as is: the bank set itself is used.
      baseline: v.questions.length ? v.baseline : { ref: bankRef(set), items },
    }))
    setBank((b) => ({ ...b, open: false }))
  }

  function changeMode(next) {
    setModeState({ busy: true, error: null })
    setSessionMode(sessionId, next)
      .then(() => {
        setModeState({ busy: false, error: null })
        onModeChanged?.()
      })
      .catch((err) => setModeState({ busy: false, error: errorText(err, 'Changing the interviewer') }))
  }

  return (
    <div className="cs-screening">
      <div className="cs-field">
        <span className="cs-label">Interviewer</span>
        <div
          className={`cs-seg${locked ? ' cs-seg--disabled' : ''}`}
          role="group"
          aria-label="Interviewer mode"
          title={locked ? MODE_LOCKED : MODE_HINT}
        >
          {[['ai_led', 'AI interviewer'], ['human_led', 'Human interviewer']].map(([m, label]) => (
            <button
              key={m}
              type="button"
              className={mode === m ? 'is-on' : ''}
              disabled={locked || modeState.busy || mode === m}
              onClick={() => changeMode(m)}
            >
              {label}
            </button>
          ))}
        </div>
        <span className="hint">{locked ? MODE_LOCKED : MODE_HINT}</span>
        {modeState.error && <div className="cs-error">{modeState.error}</div>}
      </div>

      {mode === 'ai_led' && (
        <label className="cs-switch">
          <button
            type="button"
            role="switch"
            aria-checked={value.followups}
            aria-label="AI may ask one follow-up per question"
            className={`sw${value.followups ? ' sw--on' : ''}`}
            disabled={locked}
            onClick={() => update({ followups: !value.followups })}
          >
            <span className="sw__knob" />
          </button>
          AI may ask one follow-up per question
        </label>
      )}

      <div className="cs-field">
        <div className="cs-block__head">
          <span className="cs-label">Questions ({value.questions.length})</span>
          {!locked && (
            <div className="cs-actions">
              {suggested.length > 0 && (
                <button
                  type="button"
                  className="btn btn--ghost btn--xs"
                  onClick={() => setQuestions((qs) => [...qs, ...keyed(suggested)])}
                >
                  Use AI-suggested questions ({suggested.length})
                </button>
              )}
              <button type="button" className="btn btn--ghost btn--xs" onClick={openBank}>Load from bank</button>
            </div>
          )}
        </div>

        {bank.open && (
          <div className="cs-row cs-bankpick">
            {bank.error && <span className="cs-error">{bank.error}</span>}
            {!bank.sets && !bank.error && <span className="report-muted"><Spinner size={14} /> Loading…</span>}
            {bank.sets?.length === 0 && <span className="report-muted">The bank has no question sets yet.</span>}
            {bank.sets?.length > 0 && (
              <>
                <select
                  className="select"
                  value={bank.pick}
                  aria-label="Question set"
                  onChange={(e) => setBank((b) => ({ ...b, pick: e.target.value }))}
                >
                  {bank.sets.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} · {s.type === 'behavioral' ? 'Behavioural' : 'QA'} · {s.questions.length} questions (v{s.version})
                    </option>
                  ))}
                </select>
                <button type="button" className="btn btn--primary btn--xs" onClick={addFromBank}>Add questions</button>
              </>
            )}
            <button type="button" className="btn btn--ghost btn--xs" onClick={() => setBank((b) => ({ ...b, open: false }))}>
              Close
            </button>
          </div>
        )}

        {value.loading && <div className="report-muted"><Spinner size={14} /> Loading the questions…</div>}
        {value.note && <div className="cs-note">{value.note}</div>}
        {!value.loading && value.questions.length === 0 && (
          <div className="report-muted">
            {locked ? 'No questions.' : 'No questions yet — add your own, load a set from the bank or use the AI suggestions.'}
          </div>
        )}

        <ol className="cs-qlist">
          {value.questions.map((q, i) => (
            <li key={q.key} className="cs-q">
              <span className="cs-q__num">{i + 1}</span>
              {locked ? (
                <span className="cs-q__readonly">{q.text}</span>
              ) : (
                <textarea
                  className="textarea cs-q__text"
                  rows={2}
                  value={q.text}
                  placeholder="Type a question…"
                  aria-label={`Question ${i + 1}`}
                  onChange={(e) => setQuestions((qs) => qs.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)))}
                />
              )}
              <div className="cs-q__tools">
                {locked ? (
                  <span className="cs-chip cs-chip--tag">{QUESTION_TAGS.find((t) => t.id === q.tag)?.label}</span>
                ) : (
                  <>
                    <select
                      className="select cs-q__tag"
                      value={q.tag}
                      aria-label={`Question ${i + 1} type`}
                      onChange={(e) => setQuestions((qs) => qs.map((x, j) => (j === i ? { ...x, tag: e.target.value } : x)))}
                    >
                      {QUESTION_TAGS.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
                    </select>
                    <button type="button" className="btn btn--ghost btn--xs" aria-label="Move up" disabled={i === 0}
                            onClick={() => setQuestions((qs) => moveItem(qs, i, -1))}>↑</button>
                    <button type="button" className="btn btn--ghost btn--xs" aria-label="Move down"
                            disabled={i === value.questions.length - 1}
                            onClick={() => setQuestions((qs) => moveItem(qs, i, 1))}>↓</button>
                    <button type="button" className="btn btn--ghost btn--xs"
                            onClick={() => setQuestions((qs) => qs.filter((_, j) => j !== i))}>Remove</button>
                  </>
                )}
              </div>
            </li>
          ))}
        </ol>
        {!locked && (
          <button
            type="button"
            className="btn btn--ghost btn--sm cs-add"
            onClick={() => setQuestions((qs) => [...qs, ...keyed([newQuestion()])])}
          >
            + Add question
          </button>
        )}
      </div>
    </div>
  )
}
