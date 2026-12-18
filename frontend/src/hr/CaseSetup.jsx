// ONE screen per candidate (SOW-08 §2): candidate block on top, progress Phase 1 → 2 → 3 → Report, the phase panel.
// /interviews/new renders the same screen with the phases greyed until the candidate is saved.
// ?phase=N opens that phase (the candidate list links straight to the phase that needs HR).
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { useHrEvents } from '../lib/events.js'
import { Button, Icon, LoadError, Pill, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import CandidateBlock, { useLookup } from './case/CandidateBlock.jsx'
import DeleteDraft from './case/DeleteDraft.jsx'
import PhasePanel from './case/PhasePanel.jsx'
import { nextStep, stepText } from './nextStep.js'

const PLACEHOLDER = [{ order: 1, type: 'oa' }, { order: 2, type: 'screening' }, { order: 3, type: 'interview' }]

function Stepper({ sessions, active, onPick, disabled, reportTo }) {
  const { t, lang } = useT()
  return (
    <nav className={`card tight phases four ${disabled ? 'locked' : ''}`} aria-label={t('hr.ux.phases')}>
      {(sessions || PLACEHOLDER).map((s, i) => {
        const done = s.state === 'done' && s.hr_decision === 'pass'
        const st = s.state === 'skipped' ? 'skip' : done ? 'done' : s.state && ['not_set_up', 'ready'].includes(s.state) ? 'dim' : ''
        return (
          <button key={s.order} type="button" disabled={disabled} aria-current={active === s.order ? 'step' : undefined}
            className={`phase-step ${active === s.order ? 'active' : ''}`} onClick={() => onPick(s.order)}>
            <span className={`bubble ${st}`}>{done ? <Icon name="check" size={14} /> : String(s.order).padStart(2, '0')}</span>
            <div style={{ minWidth: 0 }}>
              <div className="name">{t(`phase.${s.type}`)}</div>
              <div className="label-mono-sm muted ellipsis">
                {s.state ? t(`state.${s.state}`) : t('hr.setup.locked')}
                {s.hr_decision ? ` · ${t(`hr.decision.${s.hr_decision}`)}` : ''}
                {s.state === 'invited' && s.scheduled_at ? ` · ${fmtTime(s.scheduled_at, lang)}` : ''}
                {s.state === 'skipped' ? ` — ${s.skipped_reason}` : ''}
              </div>
            </div>
            {s.reschedule_request && <span className="dot live warn-text" title={t('hr.setup.rescheduleRequested')} style={{ marginLeft: 'auto' }} />}
            {i < 2 && <span className="rail" />}
          </button>
        )
      })}
      {reportTo
        ? <Link className="phase-step" to={reportTo}><span className="bubble dim"><Icon name="report" size={14} /></span><div className="name">{t('hr.ux.report')}</div></Link>
        : <span className="phase-step" aria-disabled="true"><span className="bubble dim"><Icon name="report" size={14} /></span><div className="muted">{t('hr.ux.report')}</div></span>}
    </nav>
  )
}

// The saved candidate as one line; the full form opens on Edit (D6).
function CandidateSummary({ data, onEdit }) {
  const { t } = useT()
  const lookup = useLookup(data.candidate_email, data.candidate_phone, data.id)
  const before = lookup?.candidates?.some((c) => c.id !== data.candidate_id)
  const [files, setFiles] = useState(null) // the attached JD / CV files: links when there are some
  useEffect(() => { hr.get(`/cases/${data.id}/files`).then(setFiles).catch(() => setFiles(null)) }, [data.id])
  return (
    <div className="case-summary">
      <span className="label-mono-sm muted">{[data.candidate_email, data.candidate_phone].filter(Boolean).join(' · ')}</span>
      <span className="label-mono-sm muted-2">{data.language === 'vi' ? 'Tiếng Việt' : 'English'}
        {['jd', 'cv'].map((k) => (files?.[k]
          ? <span key={k}> · <a href={files[k].url} target="_blank" rel="noopener noreferrer" title={files[k].name}>{k.toUpperCase()}</a></span>
          : data[`${k}_text`] ? <span key={k}> · {k.toUpperCase()}</span> : null))}
      </span>
      {lookup?.flagged && <Pill tone="danger" dot>{t('hr.ux.flaggedBefore')}</Pill>}
      {!lookup?.flagged && before && <Pill tone="human" dot>{t('hr.ux.interviewedBefore')}</Pill>}
      <Button size="sm" variant="ghost" onClick={onEdit}>{t('hr.ux.editDetails')}</Button>
    </div>
  )
}

export default function CaseSetup() {
  const { id } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const { t, lang } = useT()
  const [params, setParams] = useSearchParams()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const shown = useRef(false) // the case is on screen: a failed refresh then only toasts
  const [active, setActive] = useState(null)
  const [editing, setEditing] = useState(false)
  const load = useCallback(() => {
    if (!id) return
    hr.get(`/cases/${id}`).then((c) => {
      setData(c)
      shown.current = true
      setError(null)
      const asked = +params.get('phase')
      setActive((a) => a ?? (c.sessions.some((s) => s.order === asked) ? asked
        : c.sessions.find((s) => !(s.state === 'done' && s.hr_decision === 'pass') && s.state !== 'skipped')?.order || 3))
    }).catch((e) => { if (shown.current) toast(errText(e, t), true); else setError(errText(e, t)) })
  }, [id]) // eslint-disable-line
  useEffect(() => { shown.current = false; setData(null); setActive(null); setError(null); setEditing(false); load() }, [load])
  useHrEvents((e) => {
    load()
    if (e.type === 'reschedule_requested') toast(t('hr.setup.toastReschedule'))
    if (e.type === 'report_ready') toast(t('hr.setup.toastReport'))
  }, id)

  const pick = (order) => { setActive(order); setParams({ phase: String(order) }, { replace: true }) }
  const goToPhase = (order) => {
    pick(order)
    requestAnimationFrame(() => document.getElementById(`panel-${order}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  }

  if (id && !data) {
    return <div className="page">{error ? <LoadError message={error} onRetry={() => { setError(null); load() }} /> : <div className="skeleton" style={{ height: 160 }} />}</div>
  }
  const s = data?.sessions.find((x) => x.order === active)
  const step = data && nextStep(data)
  const stepLabel = step && stepText(step, t, (iso) => fmtTime(iso, lang))
  const reportTo = data && `/interviews/${data.id}/report`
  return (
    <div className="page">
      <div className="page-head">
        <div className="grow" style={{ minWidth: 0 }}>
          <Link to="/interviews" className="label-mono-sm muted"><Icon name="arrowLeft" size={12} /> {t('nav.candidates')}</Link>
          <h1 className="mt-8">{data ? `${data.candidate_name} · ${data.position}` : t('hr.setup.newCandidate')}</h1>
          {data && !editing && <div className="mt-8"><CandidateSummary data={data} onEdit={() => setEditing(true)} /></div>}
        </div>
        {data?.completed_at && <Pill tone={data.final_decision === 'hire' ? 'ok' : 'danger'} dot>{t('hr.setup.completedPill', { decision: t(`hr.decision.${data.final_decision}`) })}</Pill>}
        {data?.deletable && <DeleteDraft c={data} onDeleted={() => nav('/interviews')} />}
        {step?.go === 'phase' && <Button variant="primary" onClick={() => goToPhase(step.order)}>{stepLabel}<Icon name="arrowRight" size={14} /></Button>}
        {step?.go === 'report' && <Button variant="primary" onClick={() => nav(reportTo)}>{stepLabel}<Icon name="arrowRight" size={14} /></Button>}
        {step && !step.go && <span className="label-mono-sm muted">{stepLabel}</span>}
      </div>
      <div className="col gap-16">
        {(!data || editing) && (
          <div className="col gap-8">
            <CandidateBlock key={data?.id || 'new'} data={data} onCreated={(c) => nav(`/interviews/${c.id}`, { replace: true })} onSaved={(c, o) => { setData(c); if (!o?.keepOpen) setEditing(false) }} />
            {data && <div className="row"><span className="spacer" /><Button size="sm" variant="ghost" onClick={() => setEditing(false)}>{t('hr.ux.closeDetails')}</Button></div>}
          </div>
        )}
        <Stepper sessions={data?.sessions} active={active} onPick={pick} disabled={!data} reportTo={reportTo} />
        {!data && <div className="cradle muted center" style={{ padding: 40 }}>{t('hr.setup.saveToUnlock')}</div>}
        {s && <PhasePanel key={s.id} s={s} caseData={data} reload={load} onScheduleNext={() => { pick(s.order + 1); window.scrollTo({ top: 0, behavior: 'smooth' }) }} />}
      </div>
    </div>
  )
}
