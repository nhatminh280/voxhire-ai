// One phase: content, AI assistance, schedule (Done & Send invite / Change timeline / Cancel / Skip),
// reschedule request, links + interviewers, results + gate (SOW-08 §3, SOW-02, SOW-05 §6).
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { errText, hr } from '../../lib/api.js'
import { fmtTime, fromLocalInput, toLocalInput } from '../../lib/format.js'
import { isFutureLocalInput, promptCancelled, syncedStructure } from '../../lib/forms.js'
import { actions, editable, notProctored, PHASE_TITLE, profileEditable, STATE_LABEL } from '../../lib/phase.js'
import { Button, CopyPill, Field, Modal, NumberStepper, Pill, Score, Segmented, Switch, useToast } from '../../components/ui.jsx'
import CompleteDialog from './CompleteDialog.jsx'
import { InterviewInfo, OaEditor, ScreeningEditor } from './Editors.jsx'

const STATE_TONE = { done: 'ok', in_progress: 'ai', evaluating: 'ai', invited: 'human', expired: 'danger', canceled: 'dim', skipped: 'dim' }

export function StatePill({ s }) {
  return <Pill tone={STATE_TONE[s.state] || ''} dot live={s.state === 'in_progress'}>{STATE_LABEL[s.state]}{s.reschedule_request ? ' · reschedule requested' : ''}</Pill>
}

function TimelineDialog({ s, onClose, onDone, links }) {
  const toast = useToast()
  const req = s.reschedule_request
  const [when, setWhen] = useState(toLocalInput(req?.proposed?.[0]?.start || s.scheduled_at))
  const [reason, setReason] = useState(req ? `As you requested: ${req.reason}` : '')
  const [notify, setNotify] = useState(true)
  const [busy, setBusy] = useState(false)
  const people = [links?.candidate_mail_status !== undefined && 'candidate', ...(links?.interviewers || []).map((i) => i.email || i.label)].filter(Boolean)
  return (
    <Modal caps={`Phase ${s.order} · ${PHASE_TITLE[s.type]}`} title="Change timeline" onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={async () => {
        setBusy(true)
        try { const r = await hr.put(`/sessions/${s.id}/schedule`, { scheduled_at: fromLocalInput(when), reason: reason || null, notify, request_id: req?.id || null }); toast('Timeline changed — a new candidate link was mailed'); if (r.overlap_warning?.length) toast(`Warning: overlaps phase ${r.overlap_warning.join(', ')}`, true); onDone() } catch (e) { toast(errText(e), true) } finally { setBusy(false) }
      }}>Save new time</Button></>}>
      <div className="col gap-16">
        {req?.proposed?.length > 0 && (
          <Field label="Times the candidate proposed">
            <div className="row wrap gap-8">{req.proposed.map((p) => <button key={p.start} className={`btn sm ${toLocalInput(p.start) === when ? 'primary' : ''}`} onClick={() => setWhen(toLocalInput(p.start))}>{fmtTime(p.start)}</button>)}</div>
          </Field>
        )}
        <Field label="New date & time (Asia/Ho_Chi_Minh)"><input className="input mono" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
        <Field label="Reason (included in the mail, optional)"><input className="input" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        <label className="check"><input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} />Notify everyone <span className="muted-2 small">({people.join(', ') || 'candidate'})</span></label>
        <div className="muted-2 small">The old candidate link stops working (“replaced”). Later phases are not moved.</div>
      </div>
    </Modal>
  )
}

function SkipDialog({ s, onClose, onDone }) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  return (
    <Modal caps={`Phase ${s.order}`} title={`Skip ${PHASE_TITLE[s.type]}`} onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="warn" disabled={reason.trim().length < 3} onClick={async () => { try { await hr.post(`/sessions/${s.id}/skip`, { reason }); onDone() } catch (e) { toast(errText(e), true) } }}>Skip phase</Button></>}>
      <Field label="Reason (required — shown on the stepper and the final report)"><textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} autoFocus /></Field>
    </Modal>
  )
}

function Schedule({ s, links, reload, completed }) {
  const toast = useToast()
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
      toast('Invites sent'); reload()
    } catch (e) {
      if (e.detail === 'gate_closed' && confirm(`Phase ${s.order - 1} has no Pass yet. Send this invite anyway? (logged as an override)`)) { setBusy(false); return invite(true) }
      toast(errText(e), true)
    } finally { setBusy(false) }
  }
  const post = async (path, body, msg) => { try { await hr.post(path, body); toast(msg); reload() } catch (e) { toast(errText(e), true) } }
  return (
    <div className="col gap-12">
      <div className="caps">Time</div>
      {(acts.includes('invite')) && (
        <div className="row wrap gap-12" style={{ alignItems: 'flex-end' }}>
          <Field label="Start (Asia/Ho_Chi_Minh)"><input className="input mono" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
          {s.type !== 'oa'
            ? <Field label="Minutes"><NumberStepper value={dur} min={10} max={180} onChange={setDur} /></Field>
            : <span className="label-mono-sm muted">{s.duration_min} min (from the OA parts) · window 24 h</span>}
          <Button variant="primary" loading={busy} disabled={!s.content_ready} onClick={() => invite()}>Done & Send invite</Button>
          {acts.includes('skip') && <Button variant="ghost" onClick={() => setDlg('skip')}>Skip phase…</Button>}
        </div>
      )}
      {['invited', 'expired', 'in_progress', 'evaluating', 'done'].includes(s.state) && (
        <div className="row wrap">
          <span className="label-mono" style={{ color: 'var(--text)' }}>{fmtTime(s.scheduled_at)}</span>
          <span className="label-mono-sm muted">({s.duration_min}′)</span>
          {s.state === 'expired' && <Pill tone="danger">window passed, never started</Pill>}
          <span className="spacer" />
          {acts.includes('timeline') && <Button size="sm" onClick={() => setDlg('timeline')}>Change timeline</Button>}
          {acts.includes('cancel') && <Button size="sm" variant="danger" onClick={() => confirm('Cancel this phase and mail everyone?') && post(`/sessions/${s.id}/cancel`, {}, 'Canceled')}>Cancel</Button>}
          {acts.includes('skip') && s.state === 'expired' && <Button size="sm" variant="ghost" onClick={() => setDlg('skip')}>Skip…</Button>}
          {acts.includes('extend') && <Button size="sm" onClick={() => { const m = prompt('Add how many minutes?', '10'); if (m) post(`/sessions/${s.id}/oa/extend`, { minutes: +m }, `+${m} min`) }}>Extend time</Button>}
          {acts.includes('end') && <Button size="sm" variant="danger" onClick={() => confirm(s.type === 'oa' ? 'Submit the test now?' : 'End this session now?') && post(`/sessions/${s.id}/end`, {}, 'Ended')}>{s.type === 'oa' ? 'Finalize' : 'End'}</Button>}
        </div>
      )}
      {s.state === 'skipped' && (
        <div className="row"><span className="muted">Skipped — {s.skipped_reason}</span>{acts.includes('unskip') && <Button size="sm" className="right" onClick={async () => { try { await hr.del(`/sessions/${s.id}/skip`); reload() } catch (e) { toast(errText(e), true) } }}>Un-skip</Button>}</div>
      )}
      {!s.gate_open && acts.includes('invite') && <div className="alert warn small">Phase {s.order - 1} has no Pass yet — sending now asks for an override (soft gate).</div>}
      {dlg === 'timeline' && <TimelineDialog s={s} links={links} onClose={() => setDlg(null)} onDone={() => { setDlg(null); reload() }} />}
      {dlg === 'skip' && <SkipDialog s={s} onClose={() => setDlg(null)} onDone={() => { setDlg(null); reload() }} />}
    </div>
  )
}

function RequestCard({ s, links, reload }) {
  const toast = useToast()
  const [dlg, setDlg] = useState(false)
  const r = s.reschedule_request
  if (!r) return null
  return (
    <div className="alert warn">
      <div className="grow col gap-4">
        <div className="row"><Pill tone="human" dot live>reschedule requested</Pill><span className="label-mono-sm muted">{fmtTime(r.created_at)}</span></div>
        <div>“{r.reason}”</div>
        <div className="row wrap gap-8">{r.proposed.map((p) => <Pill key={p.start}>{fmtTime(p.start)}</Pill>)}{r.availability_text && <span className="small muted">· {r.availability_text}</span>}</div>
      </div>
      <div className="col gap-8">
        <Button size="sm" variant="primary" onClick={() => setDlg(true)}>Pick a time</Button>
        <Button size="sm" onClick={async () => { const note = prompt('Note to the candidate (optional)'); if (promptCancelled(note)) return; try { await hr.post(`/sessions/${s.id}/reschedule-requests/${r.id}/decline`, { note }); toast('Kept the time — candidate mailed'); reload() } catch (e) { toast(errText(e), true) } }}>Keep the time</Button>
      </div>
      {dlg && <TimelineDialog s={s} links={links} onClose={() => setDlg(false)} onDone={() => { setDlg(false); reload() }} />}
    </div>
  )
}

function People({ s, links, reload, completed }) {
  const toast = useToast()
  const [emails, setEmails] = useState('')
  const hidden = s.type === 'oa' || s.mode === 'ai_led'
  const rows = (links?.interviewers || []).filter((i) => i.hidden === hidden)
  const limit = hidden ? links?.observer_limit : links?.limit
  const call = async (fn, msg) => { try { await fn(); if (msg) toast(msg); reload() } catch (e) { toast(errText(e), true) } }
  return (
    <div className="col gap-12">
      <div className="caps">Links</div>
      <div className="row wrap">
        <span className="label-mono-sm muted" style={{ width: 96 }}>Candidate</span>
        {links?.candidate_url ? <CopyPill value={links.candidate_url} /> : <span className="muted-2 small">minted on “Done & Send invite”</span>}
        {links?.candidate_mail_status && <MailStatus status={links.candidate_mail_status} at={links.candidate_mail_at} />}
      </div>
      <div className="row">
        <span className="label-mono-sm muted" style={{ width: 96 }}>{hidden ? 'Observers' : 'Interviewers'}</span>
        <span className="label-mono-sm">{rows.length} / {limit}</span>
        {hidden && <span className="muted-2 small">({s.type === 'oa' ? 'OA' : 'AI mode'}: hidden, watch only)</span>}
        <span className="spacer" />
        {['invited', 'in_progress'].includes(s.state) && s.type !== 'oa' && !(s.type === 'screening' && s.mode === 'ai_led') && (
          <a className="btn sm" href={`/join/${s.id}?hr=1`} target="_blank" rel="noreferrer">Join as interviewer ↗</a>
        )}
      </div>
      {rows.map((p) => (
        <div key={p.id} className="row wrap" style={{ paddingLeft: 108 }}>
          <span className="small" style={{ color: 'var(--text)', minWidth: 150 }}>{p.email || <><Pill tone="dim">open link</Pill> {p.label}</>}</span>
          {p.url && <span style={{ maxWidth: 320 }}><CopyPill value={p.url} /></span>}
          {p.joined_at ? <Pill tone="ok" dot>{p.display_name} joined</Pill> : null}
          {p.last_mail_status && <MailStatus status={p.last_mail_status} at={p.last_mail_at} />}
          {!completed && <>
            <Button size="sm" variant="ghost" onClick={() => call(() => hr.post(`/sessions/${s.id}/interviewers/${p.id}/resend`), 'New link sent; the old one stopped working')}>resend</Button>
            <Button size="sm" variant="ghost" onClick={() => confirm('Revoke this link?') && call(() => hr.del(`/sessions/${s.id}/interviewers/${p.id}`), 'Revoked')}>revoke</Button>
          </>}
        </div>
      ))}
      {!completed && !['done', 'skipped', 'evaluating'].includes(s.state) && (
        <div className="row" style={{ paddingLeft: 108 }}>
          <input className="input mono" style={{ maxWidth: 360 }} placeholder="add emails, comma separated" value={emails} onChange={(e) => setEmails(e.target.value)} disabled={rows.length >= limit} />
          <Button size="sm" disabled={!emails.trim() || rows.length >= limit} onClick={() => call(() => hr.post(`/sessions/${s.id}/interviewers`, { emails: emails.split(/[,\s;]+/).filter(Boolean) }).then(() => setEmails('')), s.state === 'invited' ? 'Invited — mails sent' : 'Added — mailed with the invite')}>+ add</Button>
          <Button size="sm" variant="ghost" disabled={rows.length >= limit} onClick={() => { const label = prompt('Label for the open link (e.g. “Team lead”)'); if (label) call(() => hr.post(`/sessions/${s.id}/open-links`, { label })) }}>+ open link</Button>
        </div>
      )}
    </div>
  )
}

const MailStatus = ({ status, at }) => (
  <span className={`label-mono-sm ${status === 'sent' ? 'ok-text' : status.startsWith('failed') ? 'danger-text' : 'muted'}`}>✉ {status}{at && status === 'sent' ? ` ${fmtTime(at).split(', ').pop()}` : ''}</span>
)

const AI_STATE = {
  scheduled: 'waiting for the candidate', precheck: 'mic check', in_qa: 'asking questions', in_closing: "candidate's questions",
  disconnected: 'candidate left — waiting 5 min', awaiting_hr: 'paused — your decision', evaluating: 'grading', completed: 'graded',
  failed: 'grading failed — your decision', canceled: 'canceled',
}
const AI_REASON = {
  no_show: 'The candidate did not join.', precheck_failed: 'The microphone check did not pass in 15 minutes.',
  candidate_left: 'The candidate left and did not come back in 5 minutes.', worker_lost: 'The AI interviewer lost its connection.',
  evaluation_failed: 'The AI could not grade the session.', agent_failed: 'The AI interviewer failed during the session.',
}
const AI_CHOICE = {
  continue: ['Continue', 'Let the candidate resume where they stopped (a new 5-minute window).'],
  score_partial: ['Grade what we have', 'Close the session and grade the answers so far.'],
  reschedule: ['Reschedule', 'Pick a new time; the candidate keeps the same link.'],
  rescore: ['Grade again', 'Run the AI grading again.'],
  cancel: ['Cancel', 'Cancel this AI session.'],
}

function RescheduleDialog({ onClose, onSend }) {
  const [when, setWhen] = useState(toLocalInput(null))
  return (
    <Modal caps="AI interviewer" title="Reschedule the AI session" onClose={onClose}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!isFutureLocalInput(when)} onClick={() => onSend(fromLocalInput(when))}>Send</Button></>}>
      <Field label="New date & time (Asia/Ho_Chi_Minh)"><input className="input mono" type="datetime-local" value={when} min={toLocalInput(new Date().toISOString())} onChange={(e) => setWhen(e.target.value)} /></Field>
    </Modal>
  )
}

/** Phase 2 AI-led by voice (#15): the Orchestrator session as HR sees it, and HR's decision when it pauses. */
function VoiceStatus({ s, reload }) {
  const toast = useToast()
  const [busy, setBusy] = useState(null)
  const [picking, setPicking] = useState(false)
  const v = s.voice
  if (!v?.session_id) return null
  const d = v.hr_decision
  const decide = async (choice, extra) => {
    if (choice === 'reschedule' && !extra) { setPicking(true); return }
    if (choice === 'cancel' && !confirm('Cancel this AI session?')) return
    const body = { choice, ...extra }
    setBusy(choice)
    try { await hr.post(`/sessions/${s.id}/ai-decision`, body); toast(`${AI_CHOICE[choice][0]} — sent`); reload() } catch (e) {
      toast(e.detail?.rejected ? `Refused: ${JSON.stringify(e.detail.rejected[0])}` : errText(e), true)
    } finally { setBusy(null) }
  }
  return (
    <div className="col gap-8">
      <div className="row wrap gap-8">
        <span className="caps">AI interviewer</span>
        <Pill tone={d ? 'danger' : 'ai'} dot live={['in_qa', 'in_closing'].includes(v.state)}>{AI_STATE[v.state] || v.state}</Pill>
        {v.timer_warning && <Pill tone="human">{v.timer_warning.replace(/_/g, ' ')}</Pill>}
        <span className="spacer" />
        {['precheck', 'in_qa', 'in_closing', 'disconnected', 'scheduled'].includes(v.state) && <a className="btn sm" href={`/join/${s.id}?hr=1`} target="_blank" rel="noreferrer">Listen live ↗</a>}
      </div>
      {d && (
        <div className="alert warn col gap-8">
          <span>{AI_REASON[d.reason] || d.reason}</span>
          <div className="row wrap gap-8">{(d.options || []).map((o) => (
            <Button key={o} size="sm" variant={o === 'cancel' ? 'danger' : o === 'continue' ? 'primary' : ''} title={AI_CHOICE[o]?.[1]} loading={busy === o} disabled={!!busy} onClick={() => decide(o)}>{AI_CHOICE[o]?.[0] || o}</Button>
          ))}</div>
        </div>
      )}
      {picking && <RescheduleDialog onClose={() => setPicking(false)} onSend={(iso) => { setPicking(false); decide('reschedule', { new_scheduled_at: iso }) }} />}
      {v.notices?.length > 0 && <details className="small muted"><summary>AI notices ({v.notices.length})</summary>{v.notices.map((n, i) => <div key={i}>{n.ts ? fmtTime(new Date(n.ts * 1000).toISOString()) : ''} · {n.message || n.kind}</div>)}</details>}
    </div>
  )
}

function Results({ s, caseData, reload, onScheduleNext, completed }) {
  const toast = useToast()
  const [text, setText] = useState(s.hr_evaluation || '')
  const [close, setClose] = useState(false)
  useEffect(() => setText(s.hr_evaluation || ''), [s.hr_evaluation])
  if (!['evaluating', 'done'].includes(s.state)) return null
  const r = s.oa?.result
  const decide = async (decision) => {
    try { await hr.put(`/sessions/${s.id}/evaluation`, { text, decision }); toast(`Phase ${s.order}: ${decision}`); reload() } catch (e) { toast(errText(e), true) }
  }
  return (
    <div className="col gap-12">
      <div className="caps">Results</div>
      {s.state === 'evaluating' ? <div className="row muted"><span className="spinner" /> Evaluating — the report usually takes under a minute.</div> : (
        <div className="grid-3">
          <Score value={s.score} label={s.ai_assist ? (s.type === 'oa' ? 'Automatic score' : 'AI score') : 'Score'} />
          <div className="col gap-4 small">
            {r && <><div>Quiz <b>{r.quiz_pct ?? '—'}%</b> · Coding <b>{r.coding_pct ?? '—'}%</b></div>
              {r.coding?.map((c) => <div key={c.task_id} className="label-mono-sm muted">{c.title}: {c.passed}/{c.total} · {c.language}</div>)}</>}
            {s.verdict_hint && <div>Hint: <Pill tone={s.verdict_hint === 'pass' ? 'ok' : s.verdict_hint === 'fail' ? 'danger' : 'human'}>{s.verdict_hint}</Pill></div>}
            {!s.ai_assist && <Pill tone="dim">AI assistance off</Pill>}
          </div>
          <div className="col gap-4 small">
            {s.integrity ? <div className="row wrap gap-4">
              <Pill tone={s.integrity.confirmed ? 'danger' : ''}>{s.integrity.confirmed} confirmed</Pill>
              <Pill tone={s.integrity.unreviewed ? 'human' : ''}>{s.integrity.unreviewed} unreviewed</Pill>
            </div> : <Pill tone="dim">not proctored</Pill>}
            <Link to={`/interviews/${caseData.id}/report#phase-${s.order}`}>Open the phase report ▸</Link>
          </div>
        </div>
      )}
      {s.summary && <p className="muted small">{s.summary}</p>}
      {s.state === 'done' && (
        <div className="cradle col gap-8">
          <Field label="HR evaluation (required for Pass / Fail)"><textarea className="textarea" value={text} disabled={completed} onChange={(e) => setText(e.target.value)} placeholder="Your evaluation of this phase…" /></Field>
          <div className="row wrap">
            {['pass', 'fail', 'hold'].map((d) => <Button key={d} size="sm" disabled={completed} variant={s.hr_decision === d ? 'primary' : ''} onClick={() => decide(d)}>{d === 'pass' ? '✓ Pass' : d === 'fail' ? '✕ Fail' : '❙❙ Hold'}</Button>)}
            <span className="spacer" />
            {s.hr_decision === 'pass' && s.order < 3 && !completed && <Button size="sm" variant="primary" onClick={onScheduleNext}>Schedule Phase {s.order + 1} →</Button>}
            {s.hr_decision === 'pass' && s.order === 3 && <Link className="btn sm primary" to={`/interviews/${caseData.id}/report`}>Final report →</Link>}
            {s.hr_decision === 'fail' && !completed && <Button size="sm" variant="danger" onClick={() => setClose(true)}>Close case…</Button>}
          </div>
        </div>
      )}
      {close && <CompleteDialog caseId={caseData.id} initial="reject" initialNote={text} onClose={() => setClose(false)} onDone={() => { setClose(false); reload() }} />}
    </div>
  )
}

export default function PhasePanel({ s, caseData, reload, onScheduleNext }) {
  const toast = useToast()
  const completed = !!caseData.completed_at
  const canEdit = editable(s) && !completed
  const [structure, setStructure] = useState(s.structure)
  const [dirty, setDirty] = useState(false)
  // another phase always resets; a server refresh must not wipe edits HR has not saved yet
  useEffect(() => { setStructure(s.structure); setDirty(false) }, [s.id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setStructure((local) => syncedStructure(local, s.structure, dirty)) }, [s.structure]) // eslint-disable-line react-hooks/exhaustive-deps
  const change = (st) => { setStructure(st); setDirty(true) }
  const saveContent = async (st = structure) => {
    try { await hr.put(`/sessions/${s.id}/structure`, { structure: st }); setDirty(false); toast('Content saved'); reload() } catch (e) { toast(errText(e), true) }
  }
  const aiLocked = s.ai_assist_locked
  return (
    <section className="card raised col gap-16" id={`panel-${s.order}`}>
      <div className="row wrap">
        <span className="bubble">{String(s.order).padStart(2, '0')}</span>
        <div className="grow">
          <div className="caps">Phase {s.order}</div>
          <h2>{PHASE_TITLE[s.type]}</h2>
        </div>
        {s.type === 'screening' && (
          <Field label="Interviewer"><Segmented value={s.mode} disabled={!canEdit || s.state === 'invited'} onChange={async (m) => { try { await hr.put(`/sessions/${s.id}/mode`, { mode: m }); reload() } catch (e) { toast(errText(e), true) } }} options={[['ai_led', 'AI'], ['human_led', 'Human']]} /></Field>
        )}
        <Switch checked={s.ai_assist} disabled={!canEdit || aiLocked}
          title={aiLocked ? 'AI-led screening: the AI is the interviewer, so it cannot be switched off' : 'AI evaluation report + AI vision proctoring for this phase'}
          label={<span className="label-mono-sm">AI assistance {aiLocked ? '(required in AI mode)' : s.ai_assist ? 'on' : 'off'}</span>}
          onChange={(v) => { const st = { ...structure, ai_assist: v }; setStructure(st); saveContent(st) }} />
        <Pill tone={s.type === 'screening' && s.mode === 'ai_led' ? 'ai' : s.type === 'oa' ? 'ai' : 'human'}>{s.type === 'oa' ? 'automated' : s.mode === 'ai_led' ? 'AI-led' : 'human-led'}</Pill>
        {notProctored(s) && <Pill tone="dim">not proctored</Pill>}
        <StatePill s={s} />
      </div>

      {s.type === 'oa' && <OaEditor structure={structure} onChange={change} disabled={!canEdit} />}
      {s.type === 'screening' && <ScreeningEditor structure={structure} onChange={change} disabled={!canEdit} mode={s.mode} language={caseData.language} proctoring={profileEditable(s)} sid={s.id} />}
      {s.type === 'interview' && <InterviewInfo structure={structure} onChange={change} disabled={!canEdit} />}
      {canEdit && <div className="row"><span className="spacer" />{dirty && <span className="label-mono-sm warn-text">unsaved changes</span>}<Button size="sm" disabled={!dirty} onClick={() => saveContent()}>Save content</Button></div>}
      {!canEdit && editable(s) === false && ['invited'].includes(s.state) && <div className="muted-2 small">Content is locked after the invite. To change it, cancel and invite again.</div>}

      <div className="divider" style={{ margin: 0 }} />
      <RequestCard s={s} links={s.links} reload={reload} />
      <Schedule s={s} links={s.links} reload={reload} completed={completed} />
      <VoiceStatus s={s} reload={reload} />
      <div className="divider" style={{ margin: 0 }} />
      <People s={s} links={s.links} reload={reload} completed={completed} />
      <Results s={s} caseData={caseData} reload={reload} onScheduleNext={onScheduleNext} completed={completed} />
    </section>
  )
}
