import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from '@/components/icons.jsx'
import SchedulerModal from '@/components/SchedulerModal.jsx'
import {
  canCancel, canReschedule, formatWhen, isDraft, isFuture, localInputToIso, toLocalInput,
} from '@/utils/caseSetup.js'

// When a phase runs (SOW-13 B6). Before the invite: a start time,
// "Save" (content only) and "Done & Send invite". Once sent: "Change
// timeline" (the candidate is busy → a new time and a new invite mail) and
// "Cancel". The actions are the panel's; they throw to report a failure.
// `focusToken` > 0 focuses the time field ("Schedule Phase N+1").
export default function ScheduleBox({ session, focusToken, onSave, onSend, onReschedule, onCancel }) {
  const [when, setWhen] = useState(() => toLocalInput(session.scheduled_at))
  const [picking, setPicking] = useState(false)
  const [busy, setBusy] = useState(null) // the running action's label
  const [error, setError] = useState(null)
  const [done, setDone] = useState(null)
  const inputRef = useRef(null)

  useEffect(() => {
    if (!focusToken) return
    inputRef.current?.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
    inputRef.current?.focus({ preventScroll: true })
  }, [focusToken])

  const draft = isDraft(session)
  const reschedulable = canReschedule(session)
  if (!draft && !reschedulable && !canCancel(session)) return null

  async function run(label, action, message) {
    setBusy(label)
    setError(null)
    setDone(null)
    try {
      const finished = await action()
      if (finished !== false) setDone(message)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(null)
    }
  }

  // graceMs: how far in the past the time may be ("now" typed a minute ago).
  // A past start would mint a link that has already expired.
  function chosenTime({ graceMs }) {
    const iso = localInputToIso(when)
    if (!iso) throw new Error('Pick a start time first.')
    if (!isFuture(iso, Date.now() - graceMs)) throw new Error('Pick a time in the future.')
    return iso
  }

  function pickSlot(slot) {
    setPicking(false)
    // "Instant link": a minute from now, so it is still ahead when sent.
    setWhen(toLocalInput(slot === 'instant' ? new Date(Date.now() + 60_000) : slot))
  }

  const timeField = (
    <label className="cs-label">
      {draft ? 'Start time' : 'New start time'}
      <span className="cs-row">
        <input
          ref={inputRef}
          className="input cs-when"
          type="datetime-local"
          value={when}
          onChange={(e) => setWhen(e.target.value)}
        />
        <button type="button" className="btn btn--ghost btn--sm" onClick={() => setPicking(true)}>
          <Icon name="calendar" size={14} /> Pick a slot
        </button>
      </span>
    </label>
  )

  return (
    <div className="cs-block">
      <h3>Schedule</h3>
      {!draft && session.scheduled_at && (
        <div className="report-muted">
          <Icon name="clock" size={13} /> {session.status === 'canceled' ? 'Was scheduled for' : 'Scheduled for'}{' '}
          <b className="cs-strong">{formatWhen(session.scheduled_at)}</b>
        </div>
      )}

      {(draft || reschedulable) && timeField}

      <div className="cs-actions">
        {draft && onSave && (
          <button type="button" className="btn btn--ghost btn--sm" disabled={Boolean(busy)}
                  onClick={() => run('save', onSave, 'Saved.')}>
            {busy === 'save' ? 'Saving…' : 'Save'}
          </button>
        )}
        {draft && (
          <button type="button" className="btn btn--primary btn--sm" disabled={Boolean(busy)}
                  onClick={() => run('send', () => onSend(chosenTime({ graceMs: 5 * 60_000 })), 'Invite sent.')}>
            <Icon name="check" size={14} /> {busy === 'send' ? 'Sending…' : 'Done & Send invite'}
          </button>
        )}
        {reschedulable && (
          <button type="button" className="btn btn--primary btn--sm" disabled={Boolean(busy)}
                  onClick={() => run('move', () => onReschedule(chosenTime({ graceMs: 0 })), 'New time sent.')}>
            <Icon name="calendar" size={14} /> {busy === 'move' ? 'Changing…' : 'Change timeline'}
          </button>
        )}
        {canCancel(session) && (
          <button type="button" className="btn btn--danger btn--sm" disabled={Boolean(busy)}
                  onClick={() => run('cancel', onCancel, 'Canceled.')}>
            {busy === 'cancel' ? 'Canceling…' : 'Cancel phase'}
          </button>
        )}
        {done && <span className="report-muted">{done}</span>}
      </div>
      {error && <div className="cs-error">{error}</div>}

      {/* In <body>: under the animated .page a fixed overlay is page-sized. */}
      {picking && createPortal(
        <SchedulerModal onConfirm={pickSlot} onCancel={() => setPicking(false)} />,
        document.body,
      )}
    </div>
  )
}
