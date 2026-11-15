import { useEffect, useState } from 'react'
import { addInterviewers, listInterviewers, removeInterviewer } from '@/api/caseSetup.js'
import { errorText, formatWhen, isUnavailable, parseEmails } from '@/utils/caseSetup.js'

// The interviewers of one phase (SOW-13 B2, §5.1): HR adds them by email,
// they have no account. They get the interviewer link by mail — at once when
// the phase is scheduled, else when its invite is sent. `list` is owned by
// the phase panel (`onChange` = its state setter, updaters allowed); it is
// reloaded when `refreshKey` (status / time) changes. `readOnly` once the
// phase has run.
export default function InterviewersBox({ sessionId, list, onChange, refreshKey, scheduled, readOnly }) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [unavailable, setUnavailable] = useState(false)

  useEffect(() => {
    let alive = true
    listInterviewers(sessionId)
      .then((rows) => { if (alive) onChange(rows ?? []) })
      .catch((e) => {
        if (!alive) return
        if (isUnavailable(e)) setUnavailable(true)
        else setError(errorText(e, 'Loading the interviewers'))
      })
    return () => { alive = false }
  }, [sessionId, refreshKey, onChange])

  async function add(e) {
    e.preventDefault()
    const { valid, invalid } = parseEmails(text)
    if (invalid.length) {
      setError(`Not an email: ${invalid.join(', ')}`)
      return
    }
    if (!valid.length) return
    setBusy(true)
    setError(null)
    try {
      onChange((await addInterviewers(sessionId, valid)) ?? [])
      setText('')
    } catch (err) {
      setError(errorText(err, 'Adding interviewers'))
    } finally {
      setBusy(false)
    }
  }

  async function remove(person) {
    setBusy(true)
    setError(null)
    try {
      await removeInterviewer(sessionId, person.id)
      onChange((rows) => rows.filter((p) => p.id !== person.id))
    } catch (err) {
      setError(errorText(err, 'Removing the interviewer'))
    } finally {
      setBusy(false)
    }
  }

  if (unavailable) {
    return (
      <div className="cs-block">
        <h3>Interviewers</h3>
        <div className="cs-note">Inviting interviewers is not available yet.</div>
      </div>
    )
  }

  return (
    <div className="cs-block">
      <div className="cs-block__head">
        <h3>Interviewers</h3>
        {!readOnly && (
          <span className="hint">
            {scheduled ? 'New interviewers get the link by email right away.' : 'They get the link by email when you send the invite.'}
          </span>
        )}
      </div>
      {list.length === 0 ? (
        <div className="report-muted">No interviewer yet.</div>
      ) : (
        <ul className="cs-people">
          {list.map((p) => (
            <li key={p.id} className="cs-person">
              <span className="cs-person__who">
                <b>{p.email}</b>
                {p.display_name && <span className="report-muted"> · joined as {p.display_name}</span>}
              </span>
              <span className="report-muted">
                {p.joined_at ? `Joined ${formatWhen(p.joined_at)}` : p.invited_at ? `Invited ${formatWhen(p.invited_at)}` : 'Not invited yet'}
              </span>
              {!readOnly && (
                <button type="button" className="btn btn--ghost btn--xs" disabled={busy} onClick={() => remove(p)}>
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {!readOnly && (
        <form className="cs-row" onSubmit={add}>
          <input
            className="input cs-grow"
            value={text}
            placeholder="interviewer@company.com, another@company.com"
            aria-label="Interviewer emails"
            onChange={(e) => setText(e.target.value)}
          />
          <button className="btn btn--primary btn--sm" disabled={busy || !text.trim()}>Add</button>
        </form>
      )}
      {error && <div className="cs-error">{error}</div>}
    </div>
  )
}
