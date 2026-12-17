import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { fmtDate, fmtTime } from '../lib/format.js'
import { stepClass } from '../lib/phase.js'
import { useHrEvents } from '../lib/events.js'
import { LIST_EVENTS, debounced } from '../lib/liveReload.js'
import { Avatar, Button, Empty, Icon, LoadError, Pill, Segmented, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'
import { nextStep, stepText } from './nextStep.js'
import { filterCases, latestScore, sortCases } from './caseTable.js'
import { NO_POSITION, positionsOf } from './metrics.js'

// The live HR alert of the phase running now (phase 1 or 3), with its latest sentence; null otherwise.
const alertOf = (c) => c.sessions.find((s) => s.risk_alert)?.risk_alert || null
const needsMe = (c) => c.needs_action.length > 0 || nextStep(c).urgent

export default function CaseList() {
  const nav = useNavigate()
  const toast = useToast()
  const { t } = useT()
  const [params, setParams] = useSearchParams()
  const need = params.get('need') || ''
  const position = params.get('position') || ''
  const sort = ['name', 'score', 'created'].includes(params.get('sort')) ? params.get('sort') : 'created'
  const dir = params.get('dir') === 'asc' ? 'asc' : 'desc'
  const setParam = (pairs) => setParams((p) => {
    const n = new URLSearchParams(p)
    for (const [k, v] of Object.entries(pairs)) { if (v) n.set(k, v); else n.delete(k) }
    return n
  }, { replace: true })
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
  useEffect(() => { // open on "Needs me" when something does — once, then HR's choice sticks (a link from the overview: All)
    if (cases && !picked.current) { picked.current = true; setFilter(need || position || !actionCount ? 'all' : 'action') }
  }, [cases, actionCount]) // eslint-disable-line react-hooks/exhaustive-deps
  const f = filter || 'all'
  const shown = useMemo(() => sortCases(filterCases(cases || [], { need, position }).filter((c) => {
    if (f === 'action') return needsMe(c)
    if (f === 'open') return !c.completed_at
    if (f === 'done') return !!c.completed_at
    return true
  }), sort, dir), [cases, f, need, position, sort, dir])
  const posLabel = useMemo(() => (position === NO_POSITION ? t('dash.noPosition') : positionsOf(cases || []).find((p) => p.key === position)?.label.trim() || position), [cases, position, t])
  const sortBy = (key) => setParam({ sort: key === 'created' ? '' : key, dir: sort === key ? (dir === 'asc' ? '' : 'asc') : (key === 'name' ? 'asc' : '') })
  // A plain function, not a component: a component defined here would be a new type each render and remount the
  // header button, dropping keyboard focus after a sort or a live reload.
  const th = (k, col, className = '') => (
    <th key={k} className={className} aria-sort={sort === k ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}>
      <button type="button" className="th-sort" onClick={() => sortBy(k)}>
        {t(`hr.ux.col.${col}`)}<span className="sort-mark" aria-hidden="true">{sort === k ? (dir === 'asc' ? '↑' : '↓') : ''}</span>
      </button>
    </th>
  )

  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><h1>{t('hr.list.title')}</h1></div>
        <input className="input" style={{ width: 280, maxWidth: '100%' }} placeholder={t('hr.list.search')} aria-label={t('hr.list.search')} value={q} onChange={(e) => setQ(e.target.value)} />
        <Button variant="primary" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />{t('hr.ux.newCandidate')}</Button>
      </div>
      <div className="row wrap mb-16">
        <Segmented value={filter} onChange={setFilter} options={[['action', cases ? t('hr.ux.fNeedsMe', { n: actionCount }) : t('hr.ux.fNeedsMeBare')], ['open', t('hr.list.fOpen')], ['done', t('hr.list.fDone')], ['all', t('hr.list.fAll')]]} />
        {need && <Chip label={t('hr.ux.needChip', { label: t(`dash.needs.${need}`) })} onClear={() => setParam({ need: '' })} />}
        {position && <Chip label={t('hr.ux.positionChip', { label: posLabel })} onClear={() => setParam({ position: '' })} />}
      </div>
      {!cases && error ? <LoadError message={error} onRetry={() => { setError(null); load() }} />
        : !cases ? <div className="rows">{[1, 2, 3].map((i) => <div key={i} className="skeleton" style={{ height: 56 }} />)}</div>
        : shown.length === 0 ? (
          cases.length === 0 && !q
            ? <Empty action={<Button variant="primary" size="sm" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />{t('hr.ux.addFirst')}</Button>}>{t('hr.ux.emptyNone')}</Empty>
            : <Empty action={<Button size="sm" onClick={() => { setFilter('all'); setQ(''); setParam({ need: '', position: '' }) }}>{t('hr.ux.showAll')}</Button>}>{q ? t('hr.ux.emptySearch', { q }) : need || position ? t('hr.ux.emptyFilter') : t(`hr.ux.empty_${f}`)}</Empty>
        ) : (
          <div className="card flush table-wrap">
            <table className="table case-table">
              <thead>
                <tr>
                  {th('name', 'candidate')}
                  <th>{t('hr.ux.col.progress')}</th>
                  {th('score', 'score', 'r')}
                  <th>{t('hr.ux.col.next')}</th>
                  <th>{t('hr.ux.col.flags')}</th>
                  {th('created', 'created', 'r hide-sm')}
                </tr>
              </thead>
              <tbody>{shown.map((c) => <CaseRow key={c.id} c={c} onDeleted={load} />)}</tbody>
            </table>
          </div>
        )}
    </div>
  )
}

function Chip({ label, onClear }) {
  const { t } = useT()
  return (
    <span className="chip">{label}
      <button type="button" aria-label={t('hr.ux.clearFilter')} title={t('hr.ux.clearFilter')} onClick={onClear}><Icon name="close" size={12} /></button>
    </span>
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
  const score = latestScore(c)
  return (
    <tr className="stretch">
      <td>
        <div className="row" style={{ minWidth: 0 }}>
          <Avatar name={c.candidate_name} />
          <div style={{ minWidth: 0 }}>
            {/* the name link covers the whole row (::after): the row opens with a click, Enter, or a middle-click */}
            <Link to={href} className="name row-link link-reset ellipsis" style={{ display: 'block' }}>{c.candidate_name}</Link>
            <div className="small muted ellipsis">{c.position}</div>
          </div>
        </div>
      </td>
      <td>
        <div className="col gap-4">
          <div className="mini-progress">{c.sessions.map((s) => <i key={s.id} className={stepClass(s)} title={t('hr.list.phaseTitle', { n: s.order, state: t(`state.${s.state}`) })} />)}</div>
          <span className="label-mono-sm muted">P{cur?.order} · {cur ? t(`state.${cur.state}`) : ''}</span>
        </div>
      </td>
      <td className="r num score-cell">{score ?? <span className="muted-2">—</span>}</td>
      <td>
        <div className={`small row gap-4 ${step.urgent ? 'warn-text' : 'muted'}`}>
          {step.urgent && <Icon name="arrowRight" size={12} />}<span>{stepText(step, t, (iso) => fmtTime(iso, lang))}</span>
        </div>
      </td>
      <td>
        <div className="row gap-4 wrap above">
          {alert && <Pill tone="danger" dot live title={alert.text}>{t('hr.list.needsAttention')}</Pill>}
          {c.integrity.confirmed > 0 && <Pill tone="danger">{t('hr.list.confirmed', { n: c.integrity.confirmed })}</Pill>}
          {c.integrity.unreviewed > 0 && <Pill tone="human">{t('hr.list.unreviewed', { n: c.integrity.unreviewed })}</Pill>}
          {draftDecision && <Pill>{t('hr.list.draftPill', { decision: t(`hr.decision.${c.final_decision}`) })}</Pill>}
          {c.deletable && <DeleteDraft c={c} onDeleted={onDeleted} />}
          {quiet && <span className="muted-2 small">—</span>}
        </div>
      </td>
      <td className="r small muted num hide-sm">{fmtDate(c.created_at, lang)}</td>
    </tr>
  )
}
