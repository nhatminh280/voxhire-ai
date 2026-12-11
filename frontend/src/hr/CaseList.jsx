import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { STATE_LABEL, stepClass } from '../lib/phase.js'
import { useHrEvents } from '../lib/events.js'
import { Avatar, Button, Empty, Icon, Pill, Segmented, useToast } from '../components/ui.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'
import { nextStep } from './nextStep.js'

// The live HR alert of the phase running now (phase 1 or 3), with its latest sentence; null otherwise.
const alertOf = (c) => c.sessions.find((s) => s.risk_alert)?.risk_alert || null
const needsMe = (c) => c.needs_action.length > 0 || nextStep(c).urgent

const EMPTY = {
  action: 'Nothing needs you right now.',
  open: 'No open candidates.',
  done: 'No completed candidates yet.',
}

export default function CaseList() {
  const nav = useNavigate()
  const toast = useToast()
  const [cases, setCases] = useState(null)
  const [q, setQ] = useState('')
  const [filter, setFilter] = useState(null) // null until the first load picks "Needs me" or "All"
  const picked = useRef(false)
  const load = () => hr.get(`/cases?q=${encodeURIComponent(q)}`).then(setCases).catch((e) => toast(errText(e), true))
  useEffect(() => { const t = setTimeout(load, 250); return () => clearTimeout(t) }, [q]) // eslint-disable-line
  useHrEvents(() => load())

  const actionCount = (cases || []).filter(needsMe).length
  useEffect(() => { // open on "Needs me" when something does — once, then HR's choice sticks
    if (cases && !picked.current) { picked.current = true; setFilter(actionCount ? 'action' : 'all') }
  }, [cases, actionCount])
  const f = filter || 'all'
  const shown = useMemo(() => (cases || []).filter((c) => {
    if (f === 'action') return needsMe(c)
    if (f === 'open') return !c.completed_at
    if (f === 'done') return !!c.completed_at
    return true
  }), [cases, f])

  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><h1>Candidates</h1></div>
        <input className="input" style={{ width: 280, maxWidth: '100%' }} placeholder="Search name, email, phone, position…" aria-label="Search candidates" value={q} onChange={(e) => setQ(e.target.value)} />
        <Button variant="primary" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />New candidate</Button>
      </div>
      <div className="row mb-16">
        <Segmented value={filter} onChange={setFilter} options={[['action', cases ? `Needs me · ${actionCount}` : 'Needs me'], ['open', 'Open'], ['done', 'Completed'], ['all', 'All']]} />
      </div>
      {!cases ? <div className="rows">{[1, 2, 3].map((i) => <div key={i} className="skeleton" style={{ height: 68 }} />)}</div>
        : shown.length === 0 ? (
          cases.length === 0 && !q
            ? <Empty action={<Button variant="primary" size="sm" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />Add the first candidate</Button>}>No candidates yet.</Empty>
            : <Empty action={<Button size="sm" onClick={() => { setFilter('all'); setQ('') }}>Show all</Button>}>{q ? `Nothing matches “${q}”.` : EMPTY[f]}</Empty>
        ) : (
          <div className="rows">
            <div className="list-row list-head case-grid" aria-hidden="true">
              {['Candidate', 'Progress', 'Next step', 'Flags'].map((h) => <span key={h} className="caps">{h}</span>)}
            </div>
            {shown.map((c) => <CaseRow key={c.id} c={c} onDeleted={load} />)}
          </div>
        )}
    </div>
  )
}

function CaseRow({ c, onDeleted }) {
  const cur = c.sessions.find((s) => s.order === c.current_order)
  const step = nextStep(c)
  const href = step.go === 'report' ? `/interviews/${c.id}/report` : `/interviews/${c.id}${step.order ? `?phase=${step.order}` : ''}`
  const alert = alertOf(c)
  const draftDecision = !c.completed_at && c.final_decision
  const quiet = !alert && !c.integrity.confirmed && !c.integrity.unreviewed && !c.deletable && !draftDecision
  return (
    <div className="list-row click case-grid stretch">
      <div className="row" style={{ minWidth: 0 }}>
        <Avatar name={c.candidate_name} />
        <div style={{ minWidth: 0 }}>
          {/* the name link covers the whole row (::after): the row opens with a click, Enter, or a middle-click */}
          <Link to={href} className="name row-link link-reset ellipsis" style={{ display: 'block' }}>{c.candidate_name}</Link>
          <div className="small muted ellipsis">{c.position}</div>
        </div>
      </div>
      <div className="col gap-4">
        <div className="mini-progress">{c.sessions.map((s) => <i key={s.id} className={stepClass(s)} title={`Phase ${s.order}: ${STATE_LABEL[s.state]}`} />)}</div>
        <span className="label-mono-sm muted">P{cur?.order} · {STATE_LABEL[cur?.state]}</span>
      </div>
      <div className={`small row gap-4 ${step.urgent ? 'warn-text' : 'muted'}`}>
        {step.urgent && <Icon name="arrowRight" size={12} />}<span>{step.text}</span>
      </div>
      <div className="row gap-4 wrap above">
        {alert && <Pill tone="danger" dot live title={alert.text}>Needs attention</Pill>}
        {c.integrity.confirmed > 0 && <Pill tone="danger">{c.integrity.confirmed} confirmed</Pill>}
        {c.integrity.unreviewed > 0 && <Pill tone="human">{c.integrity.unreviewed} unreviewed</Pill>}
        {draftDecision && <Pill>{c.final_decision} (draft)</Pill>}
        {c.deletable && <DeleteDraft c={c} onDeleted={onDeleted} />}
        {quiet && <span className="muted-2 small">—</span>}
      </div>
    </div>
  )
}
