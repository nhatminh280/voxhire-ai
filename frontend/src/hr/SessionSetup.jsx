import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Icon, Spinner } from '@/components/icons.jsx'
import { approveSession, getSession, listBank, putStructure } from '@/api/sessions.js'
import { sessionLabel } from '@/utils/pipeline.js'
import {
  PHASE_KINDS, PROBLEM_KINDS, QUESTION_KINDS, bankRef, hasMinutes, newPhase, toStructure,
} from '@/utils/structure.js'

// Set up one session before approving it (SOW-10 F3.4): its phases and the
// bank items they use. The first session of a case keeps the plan review page.
const REVIEWED = ['questions', 'assignment', 'script']

export default function SessionSetup() {
  const { id } = useParams()
  const [session, setSession] = useState(null)
  const [phases, setPhases] = useState([])
  const [banks, setBanks] = useState({ sets: [], problems: [] })
  const [scheduledAt, setScheduledAt] = useState('')
  const [reviewed, setReviewed] = useState(false)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    Promise.all([getSession(id), listBank('question-sets'), listBank('problems')])
      .then(([s, sets, problems]) => {
        setSession(s)
        setPhases(s.structure?.phases ?? [])
        setBanks({ sets, problems })
      })
      .catch((e) => setError(e.message))
  }, [id])

  if (error && !session) return <Shell><div className="card" style={{ padding: 24 }}>{error}</div></Shell>
  if (!session) return <Shell><Spinner size={28} /></Shell>
  const locked = session.status !== 'draft' && session.status !== 'created'

  const update = (i, patch) => setPhases(phases.map((p, j) => (j === i ? { ...p, ...patch } : p)))
  const move = (i, d) => {
    const next = [...phases]
    ;[next[i], next[i + d]] = [next[i + d], next[i]]
    setPhases(next)
  }

  async function save() {
    setError(null)
    try {
      const saved = await putStructure(id, toStructure(session.mode, phases))
      setSession(saved)
      setStatus('Saved')
    } catch (e) {
      setError(e.message)
    }
  }

  async function approve() {
    setError(null)
    try {
      await putStructure(id, toStructure(session.mode, phases))
      await approveSession(id, {
        reviewed: REVIEWED,
        scheduledAt: scheduledAt ? new Date(scheduledAt).toISOString() : null,
      })
      window.location.href = `/interviews/${session.interview_id}`
    } catch (e) {
      setError(e.message)
    }
  }

  return (
    <Shell>
      <div className="section-head">
        <a href={`/interviews/${session.interview_id}`} className="report-muted" style={{ textDecoration: 'none' }}>
          <Icon name="arrow" size={12} style={{ transform: 'rotate(180deg)' }} /> Back to the case
        </a>
        <h1 style={{ margin: '8px 0 4px' }}>Session {session.order}: {sessionLabel(session)}</h1>
        {locked && <div className="report-muted">Approved — the structure is locked.</div>}
      </div>

      <div style={{ display: 'grid', gap: 10 }}>
        {phases.map((p, i) => (
          <div key={p.id} className="card" style={{ padding: 12, display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <label className="field">
              <span>Phase</span>
              <select className="select" value={p.kind} disabled={locked}
                      onChange={(e) => update(i, { kind: e.target.value, refs: null })}>
                {PHASE_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
              </select>
            </label>
            {hasMinutes(session.mode, p.kind) && (
              <label className="field" style={{ width: 110 }}>
                <span>{session.mode === 'human_led' ? 'Minutes (advisory)' : 'Minutes'}</span>
                <input className="input" type="number" min={1} max={240} value={p.minutes ?? ''} disabled={locked}
                       onChange={(e) => update(i, { minutes: e.target.value || null })} />
              </label>
            )}
            {QUESTION_KINDS.has(p.kind) && (
              <label className="field" style={{ minWidth: 220 }}>
                <span>Question set</span>
                <select className="select" value={p.refs?.question_set ?? ''} disabled={locked}
                        onChange={(e) => update(i, { refs: { question_set: e.target.value || null } })}>
                  <option value="">— none —</option>
                  {banks.sets.map((q) => <option key={q.id} value={bankRef(q)}>{q.name} (v{q.version})</option>)}
                </select>
              </label>
            )}
            {PROBLEM_KINDS.has(p.kind) && (
              <label className="field" style={{ minWidth: 220 }}>
                <span>Problems</span>
                <select className="select" multiple value={p.refs?.problems ?? []} disabled={locked}
                        onChange={(e) => update(i, { refs: { problems: [...e.target.selectedOptions].map((o) => o.value) } })}>
                  {banks.problems.map((b) => <option key={b.id} value={bankRef(b)}>{b.title} · {b.kind} (v{b.version})</option>)}
                </select>
              </label>
            )}
            {!locked && (
              <div style={{ display: 'flex', gap: 4, marginLeft: 'auto' }}>
                <button className="btn btn--ghost btn--xs" disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                <button className="btn btn--ghost btn--xs" disabled={i === phases.length - 1} onClick={() => move(i, 1)}>↓</button>
                <button className="btn btn--ghost btn--xs" onClick={() => setPhases(phases.filter((_, j) => j !== i))}>Remove</button>
              </div>
            )}
          </div>
        ))}
      </div>

      {!locked && (
        <>
          <button className="btn btn--ghost btn--sm" style={{ marginTop: 10 }}
                  onClick={() => setPhases([...phases, newPhase(phases)])}>+ Add phase</button>

          <div className="card" style={{ padding: 16, marginTop: 16, display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <label className="field">
              <span>Start time (optional)</span>
              <input className="input" type="datetime-local" value={scheduledAt}
                     onChange={(e) => setScheduledAt(e.target.value)} />
            </label>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={reviewed} onChange={(e) => setReviewed(e.target.checked)} />
              I reviewed this session&apos;s questions, test and script
            </label>
            <button className="btn btn--ghost btn--sm" onClick={save}>Save</button>
            <button className="btn btn--primary btn--sm" disabled={!reviewed} onClick={approve}>
              Approve &amp; send link
            </button>
            {status && <span className="report-muted">{status}</span>}
          </div>
        </>
      )}
      {error && <div style={{ color: 'var(--color-danger, #f87171)', marginTop: 10 }}>{error}</div>}
    </Shell>
  )
}

function Shell({ children }) {
  return <main className="page"><div className="container">{children}</div></main>
}
