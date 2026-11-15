import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Icon, Spinner } from '@/components/icons.jsx'
import { addSession, listSessions } from '@/api/sessions.js'
import { fetchInterview } from '@/utils/interviews.js'
import {
  ALLOWED_MODES, SESSION_TYPES, badgeClass, canWatchLive, modeLabel, pipelineOf,
  setupPath, statusLabel,
} from '@/utils/pipeline.js'

// One candidate case: its sessions as a pipeline (SOW-10 F3.3).
export default function CasePage() {
  const { id } = useParams()
  const [detail, setDetail] = useState(null)
  const [sessions, setSessions] = useState([])
  const [error, setError] = useState(null)
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let alive = true
    Promise.all([fetchInterview(id), listSessions(id)])
      .then(([d, s]) => {
        if (!alive) return
        setDetail(d)
        setSessions(pipelineOf(s))
        setError(null)
      })
      .catch((e) => alive && setError(e.message))
    return () => { alive = false }
  }, [id, reload])

  if (error) return <Shell><div className="card" style={{ padding: 24 }}>{error}</div></Shell>
  if (!detail) return <Shell><Spinner size={28} /></Shell>

  return (
    <Shell>
      <div className="section-head">
        <a href="/interviews" className="report-muted" style={{ textDecoration: 'none' }}>
          <Icon name="arrow" size={12} style={{ transform: 'rotate(180deg)' }} /> All interviews
        </a>
        <h1 style={{ margin: '8px 0 4px' }}>{detail.candidate_name || 'Candidate'}</h1>
        <div className="report-muted">{detail.position || '—'} · {detail.language === 'vi' ? 'Tiếng Việt' : 'English'}</div>
      </div>

      <div style={{ display: 'grid', gap: 12 }}>
        {sessions.map((s) => (
          <SessionCard key={s.id} caseId={id} session={s} />
        ))}
      </div>

      <AddSession caseId={id} onAdded={() => setReload((n) => n + 1)} />
    </Shell>
  )
}

function Shell({ children }) {
  return <main className="page"><div className="container">{children}</div></main>
}

function SessionCard({ caseId, session: s }) {
  return (
    <div className="card" style={{ padding: 16, display: 'flex', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
      <div style={{ fontWeight: 700, minWidth: 28, color: 'var(--color-muted)' }}>{s.order}</div>
      <div style={{ flex: 1, minWidth: 180 }}>
        <div style={{ fontWeight: 600 }}>{s.label}</div>
        <div className="report-muted" style={{ fontSize: 12.5 }}>
          {s.scheduled_at ? new Date(s.scheduled_at).toLocaleString() : 'Not scheduled'}
        </div>
      </div>
      <span className={`badge ${badgeClass(s.status)}`}>{statusLabel(s.status)}</span>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {s.status === 'draft' && (
          <a className="btn btn--primary btn--sm" href={setupPath(caseId, s)}>Set up</a>
        )}
        {s.meeting_url && s.status !== 'draft' && (
          <a className="btn btn--ghost btn--sm" href={s.meeting_url} target="_blank" rel="noreferrer">
            <Icon name="link" size={13} /> Candidate link
          </a>
        )}
        {canWatchLive(s) && (
          <a className="btn btn--ghost btn--sm" href={`/observe/${s.id}`} target="_blank" rel="noreferrer">
            <Icon name="video" size={13} /> {s.mode === 'human_led' ? 'Join as interviewer' : 'Watch live'}
          </a>
        )}
        {s.has_report && (
          <a className="btn btn--ghost btn--sm" href={`/candidate/${caseId}`}>Report</a>
        )}
      </div>
    </div>
  )
}

function AddSession({ caseId, onAdded }) {
  const [type, setType] = useState('technical')
  const [mode, setMode] = useState('human_led')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  function pickType(t) {
    setType(t)
    setMode(ALLOWED_MODES[t][0])
  }

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await addSession(caseId, { type, mode })
      await onAdded()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="card" onSubmit={submit} style={{ padding: 16, marginTop: 16, display: 'flex', gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
      <label className="field">
        <span>Add a session</span>
        <select className="select" value={type} onChange={(e) => pickType(e.target.value)}>
          {SESSION_TYPES.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
        </select>
      </label>
      <label className="field">
        <span>Run by</span>
        <select className="select" value={mode} onChange={(e) => setMode(e.target.value)}
                disabled={ALLOWED_MODES[type].length === 1}>
          {ALLOWED_MODES[type].map((m) => <option key={m} value={m}>{modeLabel(m)}</option>)}
        </select>
      </label>
      <button className="btn btn--primary btn--sm" disabled={busy}>{busy ? 'Adding…' : 'Add'}</button>
      {error && <span style={{ color: 'var(--color-danger, #f87171)' }}>{error}</span>}
    </form>
  )
}
