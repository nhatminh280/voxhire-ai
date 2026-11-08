import { useState } from 'react'
import { Icon } from '@/components/icons.jsx'
import { useDictation } from '@/hooks/useDictation.js'
import { HR_STATUS_LABEL } from '@/utils/hrQuestions.js'
import {
  polishHrQuestion,
  queueHrQuestion,
  transcribeHrQuestion,
} from '@/utils/interviews.js'

const LANG_NAME = { en: 'English', vi: 'Vietnamese' }

// HR live question, step by step: pick the part (finished parts are locked)
// → say or type the question → AI rewrites it as one question in the session
// language (with a duplicate check) → HR reviews/edits → queue it at the END
// of that part. The candidate never sees the queue; it only hears the
// question when the interviewer reaches it.
//
// Props: parts (hrQuestionParts), items (merged queue), language ('en'/'vi'),
// onQueued(item) — the page upserts it into its queue list.
export default function HrQuestionPanel({ interviewId, parts, items, language, onQueued }) {
  const [open, setOpen] = useState(false)
  const [phaseId, setPhaseId] = useState('')
  const [draft, setDraft] = useState('')
  const [review, setReview] = useState(null)
  const [busy, setBusy] = useState(null)
  const [err, setErr] = useState('')
  const dictation = useDictation()

  const selectable = parts.filter((p) => p.selectable)
  const chosen = parts.find((p) => p.id === phaseId) || null
  const sessionLanguage = LANG_NAME[language] || 'English'

  function openForm() {
    setErr('')
    setReview(null)
    setDraft('')
    const preferred = selectable.find((p) => p.status === 'current') || selectable[0]
    setPhaseId(preferred ? preferred.id : '')
    setOpen(true)
  }

  function closeForm() {
    if (dictation.recording) dictation.stop()
    setOpen(false)
    setReview(null)
    setErr('')
  }

  async function toggleMic() {
    setErr('')
    if (!dictation.recording) {
      await dictation.start()
      return
    }
    const blob = await dictation.stop()
    if (!blob) return
    setBusy('transcribe')
    try {
      const { text } = await transcribeHrQuestion(interviewId, blob)
      if (text) setDraft((prev) => (prev.trim() ? `${prev.trim()} ${text}` : text))
      else setErr('Nothing was heard — try again, or type the question.')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy(null)
    }
  }

  async function prepare(e) {
    e.preventDefault()
    if (!draft.trim() || !chosen?.selectable || busy) return
    setErr('')
    setBusy('polish')
    try {
      const result = await polishHrQuestion(interviewId, { phase_id: phaseId, text: draft.trim() })
      setReview({ ...result, edited: result.question })
    } catch (e2) {
      setErr(e2.message)
    } finally {
      setBusy(null)
    }
  }

  async function queue() {
    const text = (review?.edited || '').trim()
    if (!text || !chosen?.selectable || busy) return
    setErr('')
    setBusy('queue')
    try {
      const result = await queueHrQuestion(interviewId, { phase_id: phaseId, text })
      onQueued({ id: result.id, text, phase: phaseId, status: result.status })
      setOpen(false)
      setReview(null)
      setDraft('')
    } catch (e3) {
      setErr(e3.message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <section className="hq" aria-label="Add a question">
      <div className="hq__row" style={{ justifyContent: 'space-between' }}>
        <p className="hq__title">Your questions</p>
        {!open && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={openForm}
            disabled={!selectable.length}
            title={selectable.length ? 'Queue a question at the end of a part' : 'No part can take a question right now'}
            style={{ fontSize: 12 }}
          >
            <Icon name="spark" size={13} />
            Add a question
          </button>
        )}
      </div>

      {!open && !selectable.length && (
        <p className="hq__hint">
          {parts.length
            ? 'No part can take a question right now (finished, in its last minutes, or not a spoken part).'
            : 'Questions can be added once the session is under way.'}
        </p>
      )}

      {open && (
        <form onSubmit={prepare} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <label className="hq__hint" htmlFor="hq-part">1. Part of the interview</label>
          <select
            id="hq-part"
            className="hq__select"
            value={phaseId}
            onChange={(e) => { setPhaseId(e.target.value); setReview(null) }}
            disabled={busy !== null}
          >
            {parts.map((p) => (
              <option key={p.id} value={p.id} disabled={!p.selectable}>
                {p.title} — {p.status === 'current' ? 'now' : p.status}
                {p.reason ? ` (${p.reason})` : ''}
              </option>
            ))}
          </select>
          {chosen && !chosen.selectable && (
            <p className="hq__warn">This part can no longer take a question: {chosen.reason}.</p>
          )}

          <label className="hq__hint" htmlFor="hq-text">2. The question (speak or type, either language)</label>
          <textarea
            id="hq-text"
            className="hq__text"
            value={draft}
            onChange={(e) => { setDraft(e.target.value); setReview(null) }}
            maxLength={1000}
            placeholder="e.g. Ask how they handled a production incident…"
            disabled={busy !== null || dictation.recording}
          />
          <div className="hq__row">
            <button
              type="button"
              className={`btn btn--ghost btn--sm ${dictation.recording ? 'hq__rec' : ''}`}
              onClick={toggleMic}
              disabled={busy !== null}
              style={{ fontSize: 12 }}
            >
              <Icon name={dictation.recording ? 'mute' : 'mic'} size={13} />
              {dictation.recording ? 'Stop recording' : busy === 'transcribe' ? 'Transcribing…' : 'Dictate'}
            </button>
            <button
              type="submit"
              className="btn btn--ghost btn--sm"
              disabled={!draft.trim() || !chosen?.selectable || busy !== null || dictation.recording}
              style={{ fontSize: 12 }}
            >
              <Icon name="spark" size={13} />
              {busy === 'polish' ? 'Preparing…' : '3. Prepare with AI'}
            </button>
            <button type="button" className="btn btn--ghost btn--sm" onClick={closeForm} style={{ fontSize: 12 }}>
              Cancel
            </button>
          </div>
          {dictation.error && <p className="hq__err">{dictation.error}</p>}
          <p className="hq__hint">
            The interviewer asks it in {sessionLanguage} (the session language) when it reaches the
            end of the chosen part. It never interrupts the question under way.
          </p>
        </form>
      )}

      {open && review && (
        <div className="hq__compare">
          <span>4. Review — this exact text is asked:</span>
          <textarea
            className="hq__text"
            value={review.edited}
            onChange={(e) => setReview((r) => ({ ...r, edited: e.target.value }))}
            maxLength={500}
            disabled={busy !== null}
          />
          {review.original && review.original !== review.edited && (
            <span>Your draft: <b>{review.original}</b></span>
          )}
          {!review.polished && (
            <p className="hq__warn">AI was unavailable: this is your text as typed.</p>
          )}
          {review.duplicate_text && (
            <p className="hq__warn">
              Looks like a planned question: “{review.duplicate_text}”. Queue it only if you want it asked again.
            </p>
          )}
          <div className="hq__row">
            <button
              type="button"
              className="btn btn--primary btn--sm"
              onClick={queue}
              disabled={!review.edited.trim() || !chosen?.selectable || busy !== null}
              style={{ fontSize: 12 }}
            >
              {busy === 'queue' ? 'Queuing…' : `5. Queue at the end of ${chosen?.title || 'the part'}`}
            </button>
          </div>
        </div>
      )}

      {err && <p className="hq__err">{err}</p>}

      {items.length > 0 && (
        <ul className="hq__list">
          {items.map((item) => (
            <li key={item.id} className="hq__item">
              <span className={`hq__status hq__status--${item.status}`}>
                {HR_STATUS_LABEL[item.status] || item.status}
                {item.position && item.total && item.status === 'queued'
                  ? ` · #${item.position} of ${item.total}`
                  : ''}
              </span>
              <span>{item.text}</span>
              {item.reason && <span className="hq__hint">{item.reason}</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
