import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { stepClass } from '../lib/phase.js'
import { useHrEvents } from '../lib/events.js'
import { LIST_EVENTS, debounced } from '../lib/liveReload.js'
import { Avatar, Button, Empty, LoadError, Pill, Segmented, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'

// The live HR alert of the phase running now (phase 1 or 3), with its latest sentence; null otherwise.
const alertOf = (c) => c.sessions.find((s) => s.risk_alert)?.risk_alert || null

export default function CaseList() {
  const nav = useNavigate()
  const toast = useToast()
  const { t, lang } = useT()
  const [cases, setCases] = useState(null)
  const [error, setError] = useState(null)
  const loaded = useRef(false) // the list is on screen: a failed refresh then only toasts
  const [q, setQ] = useState('')
  const [filter, setFilter] = useState('all')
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

  const shown = useMemo(() => (cases || []).filter((c) => {
    if (filter === 'action') return c.needs_action.length > 0
    if (filter === 'open') return !c.completed_at
    if (filter === 'done') return !!c.completed_at
    return true
  }), [cases, filter])
  const actionCount = (cases || []).filter((c) => c.needs_action.length).length

  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><div className="caps">{t('hr.list.caps')}</div><h1>{t('hr.list.title')}</h1></div>
        <input className="input" style={{ width: 280 }} placeholder={t('hr.list.search')} value={q} onChange={(e) => setQ(e.target.value)} />
        <Button variant="primary" onClick={() => nav('/interviews/new')}>{t('hr.list.new')}</Button>
      </div>
      <div className="row mb-16">
        <Segmented value={filter} onChange={setFilter} options={[['all', t('hr.list.fAll')], ['action', t('hr.list.fAction', { n: actionCount })], ['open', t('hr.list.fOpen')], ['done', t('hr.list.fDone')]]} />
      </div>
      {!cases && error ? <LoadError message={error} onRetry={() => { setError(null); load() }} />
        : !cases ? <div className="rows">{[1, 2, 3].map((i) => <div key={i} className="skeleton" style={{ height: 68 }} />)}</div>
        : shown.length === 0 ? <Empty>{t('hr.list.empty')} <Link to="/interviews/new">{t('hr.list.addFirst')}</Link></Empty>
          : (
            <div className="rows">
              <div className="list-row" style={{ gridTemplateColumns: '2.2fr 1.4fr 1.6fr 1.2fr 1.2fr 1.4fr', background: 'transparent', border: 0, padding: '0 18px' }}>
                {['candidate', 'position', 'phase', 'next', 'integrity', 'decision'].map((h) => <span key={h} className="caps">{t(`hr.list.col.${h}`)}</span>)}
              </div>
              {shown.map((c) => {
                const cur = c.sessions.find((s) => s.order === c.current_order)
                return (
                  <div key={c.id} className="list-row click" style={{ gridTemplateColumns: '2.2fr 1.4fr 1.6fr 1.2fr 1.2fr 1.4fr' }} onClick={() => nav(`/interviews/${c.id}`)}>
                    <div className="row" style={{ minWidth: 0 }}>
                      <Avatar name={c.candidate_name} />
                      <div style={{ minWidth: 0 }}>
                        <div style={{ color: 'var(--text)', fontWeight: 600 }}>{c.candidate_name}</div>
                        <div className="label-mono-sm muted-2" style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.candidate_email || c.candidate_phone}</div>
                      </div>
                    </div>
                    <div className="small">{c.position}</div>
                    <div className="col gap-4">
                      <div className="mini-progress">{c.sessions.map((s) => <i key={s.id} className={stepClass(s)} title={t('hr.list.phaseTitle', { n: s.order, state: t(`state.${s.state}`) })} />)}</div>
                      <span className="label-mono-sm muted">P{cur?.order} · {cur ? t(`state.${cur.state}`) : ''}</span>
                    </div>
                    <div className="label-mono-sm muted">{c.next_event ? fmtTime(c.next_event, lang) : '—'}</div>
                    <div className="row gap-4 wrap">
                      {alertOf(c) && <Pill tone="danger" dot live title={alertOf(c).text}>{t('hr.list.needsAttention')}</Pill>}
                      {c.integrity.confirmed > 0 && <Pill tone="danger">{t('hr.list.confirmed', { n: c.integrity.confirmed })}</Pill>}
                      {c.integrity.unreviewed > 0 && <Pill tone="human">{t('hr.list.unreviewed', { n: c.integrity.unreviewed })}</Pill>}
                      {!alertOf(c) && !c.integrity.confirmed && !c.integrity.unreviewed && <span className="muted-2 small">—</span>}
                    </div>
                    <div className="col gap-4">
                      {c.completed_at ? <Pill tone={c.final_decision === 'hire' ? 'ok' : 'danger'} dot>{t('hr.list.completedPill', { decision: t(`hr.decision.${c.final_decision}`) })}</Pill>
                        : c.final_decision ? <Pill>{t('hr.list.draftPill', { decision: t(`hr.decision.${c.final_decision}`) })}</Pill> : null}
                      {c.needs_action.map((n) => <Pill key={n} tone="human" dot live>{t(`hr.list.needs.${n}`)}</Pill>)}
                      {c.deletable && <div><DeleteDraft c={c} onDeleted={load} /></div>}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
    </div>
  )
}
