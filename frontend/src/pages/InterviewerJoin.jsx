import { useEffect, useState } from 'react'
import { fetchInterviewerView } from '@/api/interviewer.js'
import { Icon, Spinner } from '@/components/icons.jsx'
import { fetchMe, getToken } from '@/utils/auth.js'
import { interviewerToken } from '@/utils/interviewerAuth.js'
import {
  NAME_KEY,
  NAME_MAX,
  cleanName,
  joinState,
  loadProblem,
  nameError,
  phaseLabel,
  roleHint,
} from '@/utils/interviewerJoin.js'
import { fmtScheduled } from '@/utils/interviews.js'
import InterviewerRoom from './InterviewerRoom.jsx'

// The interviewer link /join/:id?t= (SOW-13 B3): who is interviewed, for
// what and when, then a name → the call (<InterviewerRoom sessionId name />).
// A link holder must type a name (remembered on this device); a logged-in
// HR user opening /join/:id without ?t= joins with the login, its name
// prefilled.

const PAGE = { minHeight: '100vh', display: 'grid', placeItems: 'center', padding: 24 }
const CARD = { maxWidth: 560, width: '100%', padding: 28, display: 'flex', flexDirection: 'column', gap: 14 }

function storedName() {
  try {
    return globalThis.localStorage?.getItem(NAME_KEY) ?? ''
  } catch {
    return ''
  }
}

function rememberName(name) {
  try {
    globalThis.localStorage?.setItem(NAME_KEY, name)
  } catch {
    // private mode: the name is simply not remembered
  }
}

function Notice({ icon, title, children, action }) {
  return (
    <div style={PAGE}>
      <div className="card" style={CARD} role="status">
        <h2 style={{ margin: 0, display: 'flex', gap: 8, alignItems: 'center' }}>
          <Icon name={icon} size={20} /> {title}
        </h2>
        <p style={{ margin: 0 }}>{children}</p>
        {action}
      </div>
    </div>
  )
}

export default function InterviewerJoin({ sessionId }) {
  // The link token (?t=), kept for a reload; without one an HR login may join.
  const [linkToken] = useState(() => interviewerToken(sessionId))
  const asHr = !linkToken && Boolean(getToken())
  const [view, setView] = useState(null)
  const [failure, setFailure] = useState(null)
  const [attempt, setAttempt] = useState(0)
  const [name, setName] = useState(() => (linkToken ? storedName() : ''))
  const [loginName, setLoginName] = useState('')
  const [touched, setTouched] = useState(false)
  const [joinedAs, setJoinedAs] = useState(null)

  useEffect(() => {
    let alive = true
    fetchInterviewerView(sessionId)
      .then((v) => {
        if (!alive) return
        setView(v)
        setFailure(null)
      })
      .catch((err) => { if (alive) setFailure({ status: err.status, message: err.message }) })
    return () => { alive = false }
  }, [sessionId, attempt])

  useEffect(() => {
    if (!asHr) return undefined
    let alive = true
    fetchMe().then((user) => {
      if (!alive || !user) return
      const login = user.username || user.email || ''
      setLoginName(login)
      setName((typed) => typed || login)
    })
    return () => { alive = false }
  }, [asHr])

  if (joinedAs !== null) return <InterviewerRoom sessionId={sessionId} name={joinedAs} />

  if (failure) {
    const problem = loadProblem(failure.status)
    if (problem === 'invalid') {
      return (
        <Notice icon="shield" title="This link does not open the interview">
          The interviewer link is invalid or has expired. Ask the HR team for the latest
          invitation email.
        </Notice>
      )
    }
    if (problem === 'missing') {
      return <Notice icon="x" title="Interview not found">This interview no longer exists.</Notice>
    }
    return (
      <Notice
        icon="refresh"
        title="Could not load the interview"
        action={(
          <button type="button" className="btn btn--primary" style={{ alignSelf: 'flex-start' }}
            onClick={() => { setFailure(null); setAttempt((n) => n + 1) }}>
            Try again
          </button>
        )}
      >
        {failure.message}
      </Notice>
    )
  }

  if (!view) {
    return (
      <div style={PAGE}>
        <Spinner size={28} />
      </div>
    )
  }

  const { session, candidate, questions = [] } = view
  const state = joinState(session.status)
  const when = session.scheduled_at ? fmtScheduled(session.scheduled_at) : 'time to be announced'
  const title = `Interview with ${candidate?.name || 'the candidate'}${candidate?.position ? ` for ${candidate.position}` : ''}`
  const subtitle = `${phaseLabel(session.type, session.mode)} — ${when}`

  if (state === 'not_scheduled') {
    return (
      <Notice icon="clock" title={title}>
        {subtitle}. This interview is not scheduled yet: open the link again once the HR team
        has sent the invitation.
      </Notice>
    )
  }
  if (state === 'canceled') {
    return <Notice icon="x" title={title}>{subtitle}. This interview was canceled.</Notice>
  }
  if (state === 'ended') {
    return <Notice icon="check" title={title}>{subtitle}. This interview has ended.</Notice>
  }

  const problem = nameError(name, { required: !asHr })

  function join(e) {
    e.preventDefault()
    setTouched(true)
    if (problem) return
    const chosen = cleanName(name) || loginName
    if (linkToken) rememberName(chosen)
    setJoinedAs(chosen)
  }

  return (
    <div style={PAGE}>
      <form className="card" style={CARD} onSubmit={join}>
        <span className="eyebrow">
          <Icon name="video" size={14} /> {session.status === 'in_progress' ? 'In progress' : 'Scheduled'}
        </span>
        <h2 style={{ margin: 0 }}>{title}</h2>
        <p className="hint" style={{ margin: 0 }}>{subtitle}</p>
        <p style={{ margin: 0 }}>{roleHint(session.mode)}</p>

        <div className="field">
          <label htmlFor="iv-name">
            Your name {!asHr && <span className="req">*</span>}
          </label>
          <input
            id="iv-name"
            className="input"
            value={name}
            maxLength={NAME_MAX + 20}
            autoComplete="name"
            placeholder={asHr ? loginName || 'Your name' : 'e.g. Tran Minh Anh'}
            onChange={(e) => setName(e.target.value)}
            onBlur={() => setTouched(true)}
          />
          <span className="hint" style={touched && problem ? { color: '#ff6b6b' } : undefined}>
            {touched && problem ? problem : 'Shown to the others in the call.'}
          </span>
        </div>

        {questions.length > 0 && (
          <details>
            <summary style={{ cursor: 'pointer' }}>Prepared questions ({questions.length})</summary>
            <ol style={{ margin: '8px 0 0', paddingLeft: 20 }}>
              {questions.map((q) => <li key={q.id}>{q.text}</li>)}
            </ol>
          </details>
        )}

        <button className="btn btn--primary" type="submit" disabled={touched && Boolean(problem)}>
          <Icon name="video" size={18} /> Join the interview
        </button>
      </form>
    </div>
  )
}
