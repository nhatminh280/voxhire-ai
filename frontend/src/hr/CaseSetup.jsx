// ONE screen per candidate (SOW-08 §2): candidate block on top, progress Phase 1 → 2 → 3, the phase panel.
// /interviews/new renders the same screen with the phases greyed until the candidate is saved.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { useHrEvents } from '../lib/events.js'
import { PHASE_TITLE, STATE_LABEL } from '../lib/phase.js'
import { Button, LoadError, Pill, useToast } from '../components/ui.jsx'
import CandidateBlock from './case/CandidateBlock.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'
import PhasePanel from './case/PhasePanel.jsx'

function Stepper({ sessions, active, onPick, disabled }) {
  return (
    <div className="card tight phases" style={{ opacity: disabled ? 0.4 : 1, pointerEvents: disabled ? 'none' : 'auto' }}>
      {(sessions || [{ order: 1, type: 'oa' }, { order: 2, type: 'screening' }, { order: 3, type: 'interview' }]).map((s, i) => {
        const done = s.state === 'done' && s.hr_decision === 'pass'
        const st = s.state === 'skipped' ? 'skip' : done ? 'done' : s.state && ['not_set_up', 'ready'].includes(s.state) ? 'dim' : ''
        return (
          <div key={s.order} className={`phase-step ${active === s.order ? 'active' : ''}`} onClick={() => onPick(s.order)}>
            <span className={`bubble ${st}`}>{done ? '✓' : String(s.order).padStart(2, '0')}</span>
            <div style={{ minWidth: 0 }}>
              <div style={{ color: 'var(--text)', fontWeight: 600 }}>{PHASE_TITLE[s.type]}</div>
              <div className="label-mono-sm muted" style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                {s.state ? STATE_LABEL[s.state] : 'locked'}
                {s.hr_decision ? ` · ${s.hr_decision}` : ''}
                {s.state === 'invited' && s.scheduled_at ? ` · ${fmtTime(s.scheduled_at)}` : ''}
                {s.state === 'skipped' ? ` — ${s.skipped_reason}` : ''}
              </div>
            </div>
            {s.reschedule_request && <span className="dot live warn-text" title="reschedule requested" style={{ marginLeft: 'auto' }} />}
            {i < 2 && <span className="rail" />}
          </div>
        )
      })}
    </div>
  )
}

export default function CaseSetup() {
  const { id } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const shown = useRef(false) // the case is on screen: a failed refresh then only toasts
  const [active, setActive] = useState(null)
  const load = useCallback(() => {
    if (!id) return
    hr.get(`/cases/${id}`).then((c) => {
      setData(c)
      shown.current = true
      setError(null)
      setActive((a) => a ?? (c.sessions.find((s) => !(s.state === 'done' && s.hr_decision === 'pass') && s.state !== 'skipped')?.order || 3))
    }).catch((e) => { if (shown.current) toast(errText(e), true); else setError(errText(e)) })
  }, [id]) // eslint-disable-line
  useEffect(() => { shown.current = false; setData(null); setActive(null); setError(null); load() }, [load])
  useHrEvents((e) => {
    load()
    if (e.type === 'reschedule_requested') toast('A candidate asked for another time')
    if (e.type === 'report_ready') toast('A phase report is ready')
  }, id)

  if (id && !data) {
    return <div className="page">{error ? <LoadError message={error} onRetry={() => { setError(null); load() }} /> : <div className="skeleton" style={{ height: 160 }} />}</div>
  }
  const s = data?.sessions.find((x) => x.order === active)
  return (
    <div className="page">
      <div className="page-head">
        <div className="grow">
          <Link to="/interviews" className="label-mono-sm muted">← All candidates</Link>
          <h1 className="mt-8">{data ? `${data.candidate_name} · ${data.position}` : 'New candidate'}</h1>
        </div>
        {data?.completed_at && <Pill tone={data.final_decision === 'hire' ? 'ok' : 'danger'} dot>completed · {data.final_decision}</Pill>}
        {data?.deletable && <DeleteDraft c={data} onDeleted={() => nav('/interviews')} />}
        {data && <Button onClick={() => nav(`/interviews/${data.id}/report`)}>Final report ▸</Button>}
      </div>
      <div className="col gap-16">
        <CandidateBlock key={data?.id || 'new'} data={data} onCreated={(c) => nav(`/interviews/${c.id}`, { replace: true })} onSaved={setData} />
        <Stepper sessions={data?.sessions} active={active} onPick={setActive} disabled={!data} />
        {!data && <div className="cradle muted center" style={{ padding: 40 }}>Save the candidate to unlock the three phases.</div>}
        {s && <PhasePanel key={s.id} s={s} caseData={data} reload={load} onScheduleNext={() => { setActive(s.order + 1); window.scrollTo({ top: 0, behavior: 'smooth' }) }} />}
      </div>
    </div>
  )
}
