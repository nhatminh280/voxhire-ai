import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { stepClass } from '../lib/phase.js'
import { useHrEvents } from '../lib/events.js'
import { LIST_EVENTS, debounced } from '../lib/liveReload.js'
import { Avatar, Button, Empty, Icon, LoadError, Pill, Segmented, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'
import { nextStep, stepText } from './nextStep.js'

// The live HR alert of the phase running now (phase 1 or 3), with its latest sentence; null otherwise.
const alertOf = (c) => c.sessions.find((s) => s.risk_alert)?.risk_alert || null
const needsMe = (c) => c.needs_action.length > 0 || nextStep(c).urgent

export default function CaseList() {
  const nav = useNavigate()
  const toast = useToast()
  const { t, lang } = useT()
  const [cases, setCases] = useState(null)
  const [error, setError] = useState(null)
  const loaded = useRef(false) // the list is on screen: a failed refresh then only toasts
  const [q, setQ] = useState('')
  const [filter, setFilter] = useState(null) // null until the first load picks "Needs me" or "All"
  const picked = useRef(false)
  const load = () => hr.get(`/cases?q=${encodeURIComponent(q)}`).then((c) => { loaded.current = true; setCases(c); setError(null) }).catch((e) => {
    if (loaded.current) toast(errText(e, t), true)
    else setError(errText(e, t))
  })
  useEffect(() => { const t = setTimeout(load, 250); return () => clearTimeout(t) }, [q]) // eslint-disable-line
  const reload = useRef(null)
  reload.current = load // always the load of the current search text
  const onEvent = useMemo(() => debounced(() => reload.current(), 1000), [])
  useEffect(() => onEvent.cancel, [onEvent])
  useHrEvents((e) => { if (LIST_EVENTS.has(e.type)) onEvent() })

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
        <div className="grow"><h1>{t('hr.list.title')}</h1></div>
        <input className="input" style={{ width: 280, maxWidth: '100%' }} placeholder={t('hr.list.search')} aria-label={t('hr.list.search')} value={q} onChange={(e) => setQ(e.target.value)} />
        <Button variant="primary" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />{t('hr.ux.newCandidate')}</Button>
      </div>
      <div className="row mb-16">
        <Segmented value={filter} onChange={setFilter} options={[['action', cases ? t('hr.ux.fNeedsMe', { n: actionCount }) : t('hr.ux.fNeedsMeBare')], ['open', t('hr.list.fOpen')], ['done', t('hr.list.fDone')], ['all', t('hr.list.fAll')]]} />
      </div>
      {!cases && error ? <LoadError message={error} onRetry={() => { setError(null); load() }} />
        : !cases ? <div className="rows">{[1, 2, 3].map((i) => <div key={i} className="skeleton" style={{ height: 68 }} />)}</div>
        : shown.length === 0 ? (
          cases.length === 0 && !q
            ? <Empty action={<Button variant="primary" size="sm" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />{t('hr.ux.addFirst')}</Button>}>{t('hr.ux.emptyNone')}</Empty>
            : <Empty action={<Button size="sm" onClick={() => { setFilter('all'); setQ('') }}>{t('hr.ux.showAll')}</Button>}>{q ? t('hr.ux.emptySearch', { q }) : t(`hr.ux.empty_${f}`)}</Empty>
        ) : (
          <div className="rows">
            <div className="list-row list-head case-grid" aria-hidden="true">
              {['candidate', 'progress', 'next', 'flags'].map((h) => <span key={h} className="caps">{t(`hr.ux.col.${h}`)}</span>)}
            </div>
            {shown.map((c) => <CaseRow key={c.id} c={c} onDeleted={load} />)}
          </div>
        )}
    </div>
  )
}

function CaseRow({ c, onDeleted }) {
  const { t, lang } = useT()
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
        <div className="mini-progress">{c.sessions.map((s) => <i key={s.id} className={stepClass(s)} title={t('hr.list.phaseTitle', { n: s.order, state: t(`state.${s.state}`) })} />)}</div>
        <span className="label-mono-sm muted">P{cur?.order} · {cur ? t(`state.${cur.state}`) : ''}</span>
      </div>
      <div className={`small row gap-4 ${step.urgent ? 'warn-text' : 'muted'}`}>
        {step.urgent && <Icon name="arrowRight" size={12} />}<span>{stepText(step, t, (iso) => fmtTime(iso, lang))}</span>
      </div>
      <div className="row gap-4 wrap above">
        {alert && <Pill tone="danger" dot live title={alert.text}>{t('hr.list.needsAttention')}</Pill>}
        {c.integrity.confirmed > 0 && <Pill tone="danger">{t('hr.list.confirmed', { n: c.integrity.confirmed })}</Pill>}
        {c.integrity.unreviewed > 0 && <Pill tone="human">{t('hr.list.unreviewed', { n: c.integrity.unreviewed })}</Pill>}
        {draftDecision && <Pill>{t('hr.list.draftPill', { decision: t(`hr.decision.${c.final_decision}`) })}</Pill>}
        {c.deletable && <DeleteDraft c={c} onDeleted={onDeleted} />}
        {quiet && <span className="muted-2 small">—</span>}
      </div>
    </div>
  )
}
