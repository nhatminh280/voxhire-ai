// One phase: content, AI assistance, schedule (Done & Send invite / Change timeline / Cancel / Skip),
// reschedule request, links + interviewers, results + gate (SOW-08 §3, SOW-02, SOW-05 §6).
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { errText, hr } from '../../lib/api.js'
import { fmtHM, fmtTime, fromLocalInput, toLocalInput } from '../../lib/format.js'
import { isFutureLocalInput, syncedStructure } from '../../lib/forms.js'
import { actions, editable, mailStatusKey, NOTIFY_KINDS, notProctored, profileEditable } from '../../lib/phase.js'
import { Button, CopyPill, Field, Icon, Modal, NumberStepper, Pill, Score, Segmented, Switch, useConfirm, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'
import CompleteDialog from './CompleteDialog.jsx'
import { InterviewInfo, OaEditor, ScreeningEditor } from './Editors.jsx'

const STATE_TONE = { done: 'ok', in_progress: 'ai', evaluating: 'ai', invited: 'human', expired: 'danger', canceled: 'dim', skipped: 'dim' }

export function StatePill({ s }) {
  const { t } = useT()
  return <Pill tone={STATE_TONE[s.state] || ''} dot live={s.state === 'in_progress'}>{t(`state.${s.state}`)}{s.reschedule_request ? ` · ${t('hr.panel.rescheduleRequested')}` : ''}</Pill>
}

function TimelineDialog({ s, onClose, onDone, links }) {
  const toast = useToast()
  const { t, lang } = useT()
  const req = s.reschedule_request
  const [when, setWhen] = useState(toLocalInput(req?.proposed?.[0]?.start || s.scheduled_at))
  const [reason, setReason] = useState(req ? t('hr.timeline.asRequested', { reason: req.reason }) : '')
  const [notify, setNotify] = useState(true)
  const [busy, setBusy] = useState(false)
  const people = [links?.candidate_mail_status !== undefined && t('hr.timeline.candidate'), ...(links?.interviewers || []).map((i) => i.email || i.label)].filter(Boolean)
  return (
    <Modal caps={t('hr.panel.phaseTitle', { n: s.order, title: t(`phase.${s.type}`) })} title={t('hr.timeline.title')} onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={busy} onClick={async () => {
        setBusy(true)
        try { const r = await hr.put(`/sessions/${s.id}/schedule`, { scheduled_at: fromLocalInput(when), reason: reason || null, notify, request_id: req?.id || null }); toast(t('hr.timeline.changed')); if (r.overlap_warning?.length) toast(t('hr.timeline.overlap', { phases: r.overlap_warning.join(', ') }), true); onDone() } catch (e) { toast(errText(e, t), true) } finally { setBusy(false) }
      }}>{t('hr.timeline.save')}</Button></>}>
      <div className="col gap-16">
        {req?.proposed?.length > 0 && (
          <Field label={t('hr.timeline.proposed')}>
            <div className="row wrap gap-8">{req.proposed.map((p) => <button key={p.start} className={`btn sm ${toLocalInput(p.start) === when ? 'primary' : ''}`} onClick={() => setWhen(toLocalInput(p.start))}>{fmtTime(p.start, lang)}</button>)}</div>
          </Field>
        )}
        <Field label={t('hr.panel.newDateTime')}><input className="input mono" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
        <Field label={t('hr.timeline.reason')}><input className="input" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        <label className="check"><input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} />{t('hr.timeline.notify')} <span className="muted-2 small">({people.join(', ') || t('hr.timeline.candidate')})</span></label>
        <div className="muted-2 small">{t('hr.timeline.note')}</div>
      </div>
    </Modal>
  )
}

function SkipDialog({ s, onClose, onDone }) {
  const toast = useToast()
  const { t } = useT()
  const [reason, setReason] = useState('')
  return (
    <Modal caps={t('hr.panel.phase', { n: s.order })} title={t('hr.skip.title', { title: t(`phase.${s.type}`) })} onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button><Button variant="warn" disabled={reason.trim().length < 3} onClick={async () => { try { await hr.post(`/sessions/${s.id}/skip`, { reason }); onDone() } catch (e) { toast(errText(e, t), true) } }}>{t('hr.skip.button')}</Button></>}>
      <Field label={t('hr.skip.reason')}><textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} autoFocus /></Field>
    </Modal>
  )
}

function Schedule({ s, links, reload, completed }) {
  const toast = useToast()
  const { t, lang } = useT()
  const ask = useConfirm()
  const acts = actions(s, completed)
  const [when, setWhen] = useState(toLocalInput(s.scheduled_at))
  const [dur, setDur] = useState(s.duration_min)
  const [dlg, setDlg] = useState(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => setDur(s.duration_min), [s.duration_min])
  const invite = async (override = false) => {
    setBusy(true)
    try {
      await hr.post(`/sessions/${s.id}/invite`, { scheduled_at: fromLocalInput(when), duration_min: dur, override_gate: override })
      toast(t('hr.schedule.sent')); reload()
    } catch (e) {
      if (e.detail === 'gate_closed' && await ask({ title: t('hr.ask.overrideTitle'), body: t('hr.schedule.confirmOverride', { n: s.order - 1 }), confirmLabel: t('hr.ask.sendAnyway'), tone: 'warn' })) { setBusy(false); return invite(true) }
      toast(errText(e, t), true)
    } finally { setBusy(false) }
  }
  const post = async (path, body, msg) => { try { await hr.post(path, body); toast(msg); reload() } catch (e) { toast(errText(e, t), true) } }
  return (
    <div className="col gap-12">
      <div className="caps">{t('hr.schedule.time')}</div>
      {(acts.includes('invite')) && (
        <div className="row wrap gap-12" style={{ alignItems: 'flex-end' }}>
          <Field label={t('hr.schedule.start')}><input className="input mono" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
          {s.type !== 'oa'
            ? <Field label={t('hr.schedule.minutes')}><NumberStepper value={dur} min={10} max={180} onChange={setDur} /></Field>
            : <span className="label-mono-sm muted">{t('hr.schedule.oaDuration', { min: s.duration_min })}</span>}
          <Button variant="primary" loading={busy} disabled={!s.content_ready} onClick={() => invite()}>{t('hr.schedule.invite')}</Button>
          {acts.includes('skip') && <Button variant="ghost" onClick={() => setDlg('skip')}>{t('hr.schedule.skip')}</Button>}
        </div>
      )}
      {['invited', 'expired', 'in_progress', 'evaluating', 'done'].includes(s.state) && (
        <div className="row wrap">
          <span className="label-mono" style={{ color: 'var(--text)' }}>{fmtTime(s.scheduled_at, lang)}</span>
          <span className="label-mono-sm muted">({s.duration_min}′)</span>
          {s.state === 'expired' && <Pill tone="danger">{t('hr.schedule.windowPassed')}</Pill>}
          <span className="spacer" />
          {acts.includes('timeline') && <Button size="sm" onClick={() => setDlg('timeline')}>{t('hr.timeline.title')}</Button>}
          {acts.includes('cancel') && <Button size="sm" variant="danger" onClick={async () => await ask({ title: t('hr.schedule.confirmCancel'), confirmLabel: t('hr.ask.cancelPhase'), cancelLabel: t('hr.ask.keepIt'), tone: 'danger' }) && post(`/sessions/${s.id}/cancel`, {}, t('hr.schedule.canceled'))}>{t('common.cancel')}</Button>}
          {acts.includes('skip') && s.state === 'expired' && <Button size="sm" variant="ghost" onClick={() => setDlg('skip')}>{t('hr.schedule.skipShort')}</Button>}
          {acts.includes('extend') && <Button size="sm" onClick={async () => { const m = await ask({ title: t('hr.schedule.extend'), input: { label: t('hr.schedule.extendPrompt'), type: 'number', min: 1, initial: '10', required: true }, confirmLabel: t('hr.schedule.extend') }); if (+m > 0) post(`/sessions/${s.id}/oa/extend`, { minutes: +m }, t('hr.schedule.extended', { min: m })) }}>{t('hr.schedule.extend')}</Button>}
          {acts.includes('end') && <Button size="sm" variant="danger" onClick={async () => await ask({ title: s.type === 'oa' ? t('hr.schedule.confirmFinalize') : t('hr.schedule.confirmEnd'), confirmLabel: s.type === 'oa' ? t('hr.schedule.finalize') : t('hr.schedule.end'), tone: 'danger' }) && post(`/sessions/${s.id}/end`, {}, t('hr.schedule.ended'))}>{s.type === 'oa' ? t('hr.schedule.finalize') : t('hr.schedule.end')}</Button>}
        </div>
      )}
      {s.state === 'skipped' && (
        <div className="row"><span className="muted">{t('hr.schedule.skipped', { reason: s.skipped_reason })}</span>{acts.includes('unskip') && <Button size="sm" className="right" onClick={async () => { try { await hr.del(`/sessions/${s.id}/skip`); reload() } catch (e) { toast(errText(e, t), true) } }}>{t('hr.schedule.unskip')}</Button>}</div>
      )}
      {!s.gate_open && acts.includes('invite') && <div className="alert warn small">{t('hr.schedule.gateWarn', { n: s.order - 1 })}</div>}
      {dlg === 'timeline' && <TimelineDialog s={s} links={links} onClose={() => setDlg(null)} onDone={() => { setDlg(null); reload() }} />}
      {dlg === 'skip' && <SkipDialog s={s} onClose={() => setDlg(null)} onDone={() => { setDlg(null); reload() }} />}
    </div>
  )
}

function RequestCard({ s, links, reload }) {
  const toast = useToast()
  const { t, lang } = useT()
  const ask = useConfirm()
  const [dlg, setDlg] = useState(false)
  const r = s.reschedule_request
  if (!r) return null
  return (
    <div className="alert warn">
      <div className="grow col gap-4">
        <div className="row"><Pill tone="human" dot live>{t('hr.panel.rescheduleRequested')}</Pill><span className="label-mono-sm muted">{fmtTime(r.created_at, lang)}</span></div>
        <div>“{r.reason}”</div>
        <div className="row wrap gap-8">{r.proposed.map((p) => <Pill key={p.start}>{fmtTime(p.start, lang)}</Pill>)}{r.availability_text && <span className="small muted">· {r.availability_text}</span>}</div>
      </div>
      <div className="col gap-8">
        <Button size="sm" variant="primary" onClick={() => setDlg(true)}>{t('hr.request.pick')}</Button>
        <Button size="sm" onClick={async () => { const note = await ask({ title: t('hr.ask.keepTitle'), input: { label: t('hr.request.notePrompt') }, confirmLabel: t('hr.request.keep') }); if (note === null) return; try { await hr.post(`/sessions/${s.id}/reschedule-requests/${r.id}/decline`, { note: note.trim() || null }); toast(t('hr.request.kept')); reload() } catch (e) { toast(errText(e, t), true) } }}>{t('hr.request.keep')}</Button>
      </div>
      {dlg && <TimelineDialog s={s} links={links} onClose={() => setDlg(false)} onDone={() => { setDlg(false); reload() }} />}
    </div>
  )
}

function EntryStatus({ entry }) {
  const { t } = useT()
  if (!entry) return null
  return <>
    <Pill tone={entry.verified ? 'ok' : 'dim'} dot={entry.verified}>{t(entry.verified ? 'hr.people.verified' : 'hr.people.notVerified')}</Pill>
    {entry.devices > 1 && <Pill tone="human">{t('hr.people.devices', { n: entry.devices })}</Pill>}
  </>
}

function People({ s, links, reload, completed }) {
  const toast = useToast()
  const { t } = useT()
  const ask = useConfirm()
  const [emails, setEmails] = useState('')
  const [entry, setEntry] = useState(null) // { code, minutes, name }: a code to read out
  const hidden = s.type === 'oa' || s.mode === 'ai_led'
  const rows = (links?.interviewers || []).filter((i) => i.hidden === hidden)
  const limit = hidden ? links?.observer_limit : links?.limit
  const canCode = ['invited', 'in_progress'].includes(s.state)
  const getCode = async (participant_id, name) => { try { setEntry({ ...await hr.post(`/sessions/${s.id}/entry-code`, { participant_id }), name }) } catch (e) { toast(errText(e, t), true) } }
  const call = async (fn, msg) => { try { await fn(); if (msg) toast(msg); reload() } catch (e) { toast(errText(e, t), true) } }
  return (
    <div className="col gap-12">
      <div className="caps">{t('hr.people.links')}</div>
      <div className="row wrap">
        <span className="label-mono-sm muted" style={{ width: 96 }}>{t('hr.people.candidate')}</span>
        {links?.candidate_url ? <CopyPill value={links.candidate_url} /> : <span className="muted-2 small">{t('hr.people.minted')}</span>}
        {links?.candidate_mail_status && <MailStatus status={links.candidate_mail_status} at={links.candidate_mail_at} />}
        <EntryStatus entry={links?.candidate_entry} />
        {links?.candidate_entry && canCode && <Button size="sm" variant="ghost" onClick={() => getCode(null, t('hr.people.candidate'))}>{t('hr.people.getCode')}</Button>}
      </div>
      <div className="row">
        <span className="label-mono-sm muted" style={{ width: 96 }}>{hidden ? t('hr.people.observers') : t('hr.people.interviewers')}</span>
        <span className="label-mono-sm">{rows.length} / {limit}</span>
        {hidden && <span className="muted-2 small">({t(s.type === 'oa' ? 'hr.people.hiddenOa' : 'hr.people.hiddenAi')})</span>}
        <span className="spacer" />
        {['invited', 'in_progress'].includes(s.state) && s.type !== 'oa' && !(s.type === 'screening' && s.mode === 'ai_led') && (
          <a className="btn sm" href={`/join/${s.id}?hr=1`} target="_blank" rel="noreferrer">{t('hr.people.join')}</a>
        )}
      </div>
      {rows.map((p) => (
        <div key={p.id} className="row wrap" style={{ paddingLeft: 108 }}>
          <span className="small" style={{ color: 'var(--text)', minWidth: 150 }}>{p.email || <><Pill tone="dim">{t('hr.people.openLink')}</Pill> {p.label}</>}</span>
          {p.url && <span style={{ maxWidth: 320 }}><CopyPill value={p.url} /></span>}
          {p.joined_at ? <Pill tone="ok" dot>{t('hr.people.joined', { name: p.display_name })}</Pill> : null}
          {p.last_mail_status && <MailStatus status={p.last_mail_status} at={p.last_mail_at} />}
          <EntryStatus entry={p.entry} />
          {p.entry && (canCode || s.state === 'evaluating') && <Button size="sm" variant="ghost" onClick={() => getCode(p.id, p.email)}>{t('hr.people.getCode')}</Button>}
          {!completed && <>
            <Button size="sm" variant="ghost" onClick={() => call(() => hr.post(`/sessions/${s.id}/interviewers/${p.id}/resend`), t('hr.people.resent'))}>{t('hr.people.resend')}</Button>
            <Button size="sm" variant="ghost" onClick={async () => await ask({ title: t('hr.people.confirmRevoke'), confirmLabel: t('hr.people.revoke'), tone: 'danger' }) && call(() => hr.del(`/sessions/${s.id}/interviewers/${p.id}`), t('hr.people.revoked'))}>{t('hr.people.revoke')}</Button>
          </>}
        </div>
      ))}
      {!completed && !['done', 'skipped', 'evaluating'].includes(s.state) && (
        <div className="row" style={{ paddingLeft: 108 }}>
          <input className="input mono" style={{ maxWidth: 360 }} placeholder={t('hr.people.addPlaceholder')} value={emails} onChange={(e) => setEmails(e.target.value)} disabled={rows.length >= limit} />
          <Button size="sm" disabled={!emails.trim() || rows.length >= limit} onClick={() => call(() => hr.post(`/sessions/${s.id}/interviewers`, { emails: emails.split(/[,\s;]+/).filter(Boolean) }).then(() => setEmails('')), t(s.state === 'invited' ? 'hr.people.addedInvited' : 'hr.people.addedLater'))}>{t('hr.people.add')}</Button>
          <Button size="sm" variant="ghost" disabled={rows.length >= limit} onClick={async () => { const label = await ask({ title: t('hr.people.addOpen'), input: { label: t('hr.people.labelPrompt'), required: true }, confirmLabel: t('hr.people.addOpen') }); if (label?.trim()) call(() => hr.post(`/sessions/${s.id}/open-links`, { label: label.trim() })) }}>{t('hr.people.addOpen')}</Button>
        </div>
      )}
      {entry && <EntryCodeDialog entry={entry} onClose={() => setEntry(null)} />}
    </div>
  )
}

function EntryCodeDialog({ entry, onClose }) {
  const { t } = useT()
  return (
    <Modal caps={entry.name} title={t('hr.people.codeTitle')} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>{t('common.close')}</Button>}>
      <div className="mono center" style={{ fontSize: 36, letterSpacing: '.3em', padding: '8px 0 16px' }}>{entry.code}</div>
      <p className="muted">{t('hr.people.codeBody', { n: entry.minutes })}</p>
    </Modal>
  )
}

function MailStatus({ status, at }) {
  const { t, lang } = useT()
  return (
    <span className={`label-mono-sm ${status === 'sent' ? 'ok-text' : status.startsWith('failed') ? 'danger-text' : 'muted'}`} title={status}>
      ✉ {t(`mail.${mailStatusKey(status)}`)}{at && status === 'sent' ? ` ${fmtHM(at, lang)}` : ''}
    </span>
  )
}

const AI_STATES = ['scheduled', 'precheck', 'in_qa', 'in_closing', 'disconnected', 'awaiting_hr', 'evaluating', 'completed', 'failed', 'canceled']
const AI_REASONS = ['no_show', 'precheck_failed', 'candidate_left', 'worker_lost', 'evaluation_failed', 'agent_failed']
const AI_CHOICES = ['continue', 'score_partial', 'reschedule', 'rescore', 'cancel']

function RescheduleDialog({ onClose, onSend }) {
  const { t } = useT()
  const [when, setWhen] = useState(toLocalInput(null))
  return (
    <Modal caps={t('hr.ai.caps')} title={t('hr.ai.rescheduleTitle')} onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" disabled={!isFutureLocalInput(when)} onClick={() => onSend(fromLocalInput(when))}>{t('hr.ai.send')}</Button></>}>
      <Field label={t('hr.panel.newDateTime')}><input className="input mono" type="datetime-local" value={when} min={toLocalInput(new Date().toISOString())} onChange={(e) => setWhen(e.target.value)} /></Field>
    </Modal>
  )
}

/** Phase 2 AI-led by voice (#15): the Orchestrator session as HR sees it, and HR's decision when it pauses. */
function VoiceStatus({ s, reload }) {
  const toast = useToast()
  const { t, lang } = useT()
  const ask = useConfirm()
  const [busy, setBusy] = useState(null)
  const [picking, setPicking] = useState(false)
  const v = s.voice
  if (!v?.session_id) return null
  const d = v.hr_decision
  const decide = async (choice, extra) => {
    if (choice === 'reschedule' && !extra) { setPicking(true); return }
    if (choice === 'cancel' && !await ask({ title: t('hr.ai.confirmCancel'), confirmLabel: t('hr.ask.cancelSession'), cancelLabel: t('hr.ask.keepIt'), tone: 'danger' })) return
    const body = { choice, ...extra }
    setBusy(choice)
    try { await hr.post(`/sessions/${s.id}/ai-decision`, body); toast(t('hr.ai.sent', { choice: t(`hr.aiChoice.${choice}`) })); reload() } catch (e) {
      toast(e.detail?.rejected ? t('hr.ai.refused', { why: JSON.stringify(e.detail.rejected[0]) }) : errText(e, t), true)
    } finally { setBusy(null) }
  }
  return (
    <div className="col gap-8">
      <div className="row wrap gap-8">
        <span className="caps">{t('hr.ai.caps')}</span>
        <Pill tone={d ? 'danger' : 'ai'} dot live={['in_qa', 'in_closing'].includes(v.state)}>{AI_STATES.includes(v.state) ? t(`hr.aiState.${v.state}`) : v.state}</Pill>
        {v.timer_warning && <Pill tone="human">{t(`hr.timerWarning.${v.timer_warning}`)}</Pill>}
        <span className="spacer" />
        {['precheck', 'in_qa', 'in_closing', 'disconnected', 'scheduled'].includes(v.state) && <a className="btn sm" href={`/join/${s.id}?hr=1`} target="_blank" rel="noreferrer">{t('hr.ai.listen')}</a>}
      </div>
      {d && (
        <div className="alert warn col gap-8">
          <span>{AI_REASONS.includes(d.reason) ? t(`hr.aiReason.${d.reason}`) : d.reason}</span>
          <div className="row wrap gap-8">{(d.options || []).map((o) => (
            <Button key={o} size="sm" variant={o === 'cancel' ? 'danger' : o === 'continue' ? 'primary' : ''} title={AI_CHOICES.includes(o) ? t(`hr.aiChoice.${o}Hint`) : undefined} loading={busy === o} disabled={!!busy} onClick={() => decide(o)}>{AI_CHOICES.includes(o) ? t(`hr.aiChoice.${o}`) : o}</Button>
          ))}</div>
        </div>
      )}
      {picking && <RescheduleDialog onClose={() => setPicking(false)} onSend={(iso) => { setPicking(false); decide('reschedule', { new_scheduled_at: iso }) }} />}
      {v.notices?.length > 0 && <details className="small muted"><summary>{t('hr.ai.notices', { n: v.notices.length })}</summary>{v.notices.map((n, i) => <div key={i}>{n.ts ? fmtTime(new Date(n.ts * 1000).toISOString(), lang) : ''} · {NOTIFY_KINDS.includes(n.kind) ? t(`notify.${n.kind}`) : (n.message || n.kind)}</div>)}</details>}
    </div>
  )
}

function Results({ s, caseData, reload, onScheduleNext, completed }) {
  const toast = useToast()
  const { t } = useT()
  const [text, setText] = useState(s.hr_evaluation || '')
  const [close, setClose] = useState(false)
  useEffect(() => setText(s.hr_evaluation || ''), [s.hr_evaluation])
  if (!['evaluating', 'done'].includes(s.state)) return null
  const r = s.oa?.result
  const decide = async (decision) => {
    try { await hr.put(`/sessions/${s.id}/evaluation`, { text, decision }); toast(t('hr.results.decided', { n: s.order, decision: t(`hr.decision.${decision}`) })); reload() } catch (e) { toast(errText(e, t), true) }
  }
  return (
    <div className="col gap-12">
      <div className="caps">{t('hr.results.title')}</div>
      {s.state === 'evaluating' ? <div className="row muted"><span className="spinner" /> {t('hr.results.evaluating')}</div> : (
        <div className="grid-3">
          <Score value={s.score} label={s.ai_assist ? (s.type === 'oa' ? t('hr.results.autoScore') : t('hr.results.aiScore')) : t('hr.results.score')} />
          <div className="col gap-4 small">
            {r && <><div>{t('hr.results.quiz')} <b>{r.quiz_pct ?? '—'}%</b> · {t('hr.results.coding')} <b>{r.coding_pct ?? '—'}%</b></div>
              {r.coding?.map((c) => <div key={c.task_id} className="label-mono-sm muted">{c.title}: {c.passed}/{c.total} · {c.language}</div>)}</>}
            {s.verdict_hint && <div>{t('hr.results.hint')} <Pill tone={s.verdict_hint === 'pass' ? 'ok' : s.verdict_hint === 'fail' ? 'danger' : 'human'}>{t(`hr.decision.${s.verdict_hint}`)}</Pill></div>}
            {!s.ai_assist && <Pill tone="dim">{t('hr.results.aiOff')}</Pill>}
          </div>
          <div className="col gap-4 small">
            {s.integrity ? <div className="row wrap gap-4">
              <Pill tone={s.integrity.confirmed ? 'danger' : ''}>{t('hr.list.confirmed', { n: s.integrity.confirmed })}</Pill>
              <Pill tone={s.integrity.unreviewed ? 'human' : ''}>{t('hr.list.unreviewed', { n: s.integrity.unreviewed })}</Pill>
            </div> : <Pill tone="dim">{t('hr.panel.notProctored')}</Pill>}
            <Link className="btn sm" style={{ alignSelf: 'flex-start' }} to={`/interviews/${caseData.id}/report?phase=${s.order}`}><Icon name="report" size={14} />{t('hr.ux.openPhaseReport', { n: s.order })}</Link>
          </div>
        </div>
      )}
      {s.summary && <p className="muted small">{s.summary}</p>}
      {s.state === 'done' && (
        <div className="cradle col gap-8">
          <Field label={t('hr.results.evalLabel')}><textarea className="textarea" value={text} disabled={completed} onChange={(e) => setText(e.target.value)} placeholder={t('hr.results.evalPlaceholder')} /></Field>
          <div className="row wrap">
            {['pass', 'fail', 'hold'].map((d) => <Button key={d} size="sm" disabled={completed} variant={s.hr_decision === d ? 'primary' : ''} onClick={() => decide(d)}>{d === 'pass' ? '✓ ' : d === 'fail' ? '✕ ' : '❙❙ '}{t(`hr.decision.${d}`)}</Button>)}
            <span className="spacer" />
            {s.hr_decision === 'pass' && s.order < 3 && !completed && <Button size="sm" variant="primary" onClick={onScheduleNext}>{t('hr.results.scheduleNext', { n: s.order + 1 })}</Button>}
            {s.hr_decision === 'pass' && s.order === 3 && <Link className="btn sm primary" to={`/interviews/${caseData.id}/report`}>{t('hr.results.finalReport')}</Link>}
            {s.hr_decision === 'fail' && !completed && <Button size="sm" variant="danger" onClick={() => setClose(true)}>{t('hr.results.closeCase')}</Button>}
          </div>
        </div>
      )}
      {close && <CompleteDialog caseId={caseData.id} initial="reject" initialNote={text} onClose={() => setClose(false)} onDone={() => { setClose(false); reload() }} />}
    </div>
  )
}

export default function PhasePanel({ s, caseData, reload, onScheduleNext }) {
  const toast = useToast()
  const { t } = useT()
  const completed = !!caseData.completed_at
  const canEdit = editable(s) && !completed
  const [structure, setStructure] = useState(s.structure)
  const [dirty, setDirty] = useState(false)
  // another phase always resets; a server refresh must not wipe edits HR has not saved yet
  useEffect(() => { setStructure(s.structure); setDirty(false) }, [s.id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setStructure((local) => syncedStructure(local, s.structure, dirty)) }, [s.structure]) // eslint-disable-line react-hooks/exhaustive-deps
  const change = (st) => { setStructure(st); setDirty(true) }
  const saveContent = async (st = structure) => {
    try { await hr.put(`/sessions/${s.id}/structure`, { structure: st }); setDirty(false); toast(t('hr.panel.saved')); reload() } catch (e) { toast(errText(e, t), true) }
  }
  const aiLocked = s.ai_assist_locked
  // The panel shows what matters in this state first; the rest folds away (still one click).
  const stage = ['not_set_up', 'ready', 'canceled'].includes(s.state) ? 'setup'
    : ['evaluating', 'done'].includes(s.state) ? 'done' : s.state === 'skipped' ? 'skipped' : 'live'
  const modeLabel = s.type === 'oa' ? t('hr.panel.automated') : s.mode === 'ai_led' ? t('hr.panel.aiLed') : t('hr.panel.humanLed')

  const content = (
    <>
      <div className="row wrap gap-16">
        {s.type === 'screening' && (
          <Field label={t('hr.panel.interviewer')}><Segmented value={s.mode} disabled={!canEdit || s.state === 'invited'} onChange={async (m) => { try { await hr.put(`/sessions/${s.id}/mode`, { mode: m }); reload() } catch (e) { toast(errText(e, t), true) } }} options={[['ai_led', t('hr.panel.modeAi')], ['human_led', t('hr.panel.modeHuman')]]} /></Field>
        )}
        <Switch checked={s.ai_assist} disabled={!canEdit || aiLocked}
          title={aiLocked ? t('hr.panel.aiLockedTitle') : t('hr.panel.aiTitle')}
          label={<span className="label-mono-sm">{t('hr.panel.aiAssist')} {aiLocked ? t('hr.panel.aiRequired') : s.ai_assist ? t('hr.panel.on') : t('hr.panel.off')}</span>}
          onChange={(v) => { const st = { ...structure, ai_assist: v }; setStructure(st); saveContent(st) }} />
      </div>
      {s.type === 'oa' && <OaEditor structure={structure} onChange={change} disabled={!canEdit} />}
      {s.type === 'screening' && <ScreeningEditor structure={structure} onChange={change} disabled={!canEdit} mode={s.mode} language={caseData.language} proctoring={profileEditable(s)} sid={s.id} />}
      {s.type === 'interview' && <InterviewInfo structure={structure} onChange={change} disabled={!canEdit} />}
      {canEdit && <div className="row"><span className="spacer" />{dirty && <span className="label-mono-sm warn-text">{t('hr.panel.unsaved')}</span>}<Button size="sm" disabled={!dirty} onClick={() => saveContent()}>{t('hr.panel.saveContent')}</Button></div>}
      {!canEdit && ['invited'].includes(s.state) && <div className="muted-2 small">{t('hr.panel.locked')}</div>}
    </>
  )
  const fold = (title, body) => (
    <details className="fold">
      <summary><Icon name="chevronRight" size={12} />{title}</summary>
      <div className="fold-body">{body}</div>
    </details>
  )
  const people = <People s={s} links={s.links} reload={reload} completed={completed} />
  const schedule = <Schedule s={s} links={s.links} reload={reload} completed={completed} />

  return (
    <section className="card raised col gap-16" id={`panel-${s.order}`}>
      <div className="row wrap">
        <span className="bubble">{String(s.order).padStart(2, '0')}</span>
        <div className="grow">
          <h2>{t(`phase.${s.type}`)}</h2>
          <div className="status-line">{t('hr.panel.phase', { n: s.order })} · {modeLabel} · {notProctored(s) ? t('hr.panel.notProctored') : t('hr.ux.proctored')}{!s.ai_assist ? ` · ${t('hr.ux.aiOff')}` : ''}</div>
        </div>
        <StatePill s={s} />
      </div>

      {stage === 'setup' && <>
        <div className="col gap-12"><div className="caps">{t('hr.ux.content')}</div>{content}</div>
        <div className="divider" style={{ margin: 0 }} />
        {schedule}
        {fold(s.type === 'oa' || s.mode === 'ai_led' ? t('hr.ux.observersLinks') : t('hr.ux.interviewersLinks'), people)}
      </>}

      {stage === 'live' && <>
        <RequestCard s={s} links={s.links} reload={reload} />
        <VoiceStatus s={s} reload={reload} />
        {schedule}
        <div className="divider" style={{ margin: 0 }} />
        {people}
        {fold(t('hr.ux.content'), content)}
      </>}

      {stage === 'done' && <>
        <VoiceStatus s={s} reload={reload} />
        <Results s={s} caseData={caseData} reload={reload} onScheduleNext={onScheduleNext} completed={completed} />
        {fold(t('hr.ux.timeLinksPeople'), <>{schedule}{people}</>)}
        {fold(t('hr.ux.content'), content)}
      </>}

      {stage === 'skipped' && <>
        {schedule}
        {fold(t('hr.ux.content'), content)}
      </>}
    </section>
  )
}
