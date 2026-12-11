// Final report (SOW-07): AI roll-up over all phases, integrity timeline with ▶ (t − 5 s) + HR review,
// transcript jumps, Phase 3 stations + scorecards, decision history, Complete + outcome mail.
import { useCallback, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { errText, hr } from '../lib/api.js'
import { candidateQuestionsOf } from '../lib/candidateQuestions.js'
import { fmtClock, fmtTime, KIND_LABEL, LANG_LABEL, mmss } from '../lib/format.js'
import { useHrEvents } from '../lib/events.js'
import { coverageText, eventLabel, findingTone, formatServerCheck, infoReason, isServerEvent, isStale, notCheckedText, openForPrint, pct, pillTone, riskLabel, riskTone, splitEvents } from '../lib/integrity.js'
import { notProctored, PHASE_TITLE, STATE_LABEL } from '../lib/phase.js'
import { Button, Card, Field, Icon, Modal, Pill, Score, Segmented, useConfirm, useToast } from '../components/ui.jsx'
import CompleteDialog from './case/CompleteDialog.jsx'

function VideoModal({ jump, title, onClose }) {
  const ref = useRef(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    const v = ref.current
    if (!v) return undefined
    const seek = () => { v.currentTime = jump.seek_s; v.play().catch(() => {}) }
    v.addEventListener('loadedmetadata', seek, { once: true })
    v.addEventListener('error', () => setErr(jump.status === 'processing' ? 'Video processing — try again in a minute.' : 'Video unavailable.'), { once: true })
    return () => v.removeEventListener('loadedmetadata', seek)
  }, [jump])
  return (
    <Modal caps={`recording · jump to ${mmss(jump.seek_s)}`} title={title} onClose={onClose} wide>
      {err ? <div className="alert warn">{err}</div> : <video ref={ref} src={jump.url} controls style={{ width: '100%', borderRadius: 12, background: '#000' }} />}
    </Modal>
  )
}

const JumpBtn = ({ jump, onJump, label }) => {
  if (!jump) return <span className="label-mono-sm muted-2" title="no recording covers this moment">no video</span>
  if (jump.deleted) return <span className="label-mono-sm muted-2">deleted after 90 days</span>
  return <button className="btn sm" onClick={() => onJump(jump, label)}>▶ {mmss(jump.seek_s)}</button>
}

function EventRow({ e, onJump, onReview }) {
  const [zoom, setZoom] = useState(null)
  const serverCheck = formatServerCheck(e.details)
  return (
    <div className="list-row" style={{ opacity: e.counted ? (isStale(e) ? 0.8 : 1) : 0.6, gridTemplateColumns: '1.6fr 1fr 1.6fr 1.4fr', padding: '10px 14px' }}>
      <div className="col gap-4">
        <div className="row gap-8 wrap">
          <Pill tone={pillTone(e)} dot>{eventLabel(e)}</Pill>
          {isServerEvent(e) && <Pill tone="ai">server</Pill>}
          {isStale(e) && <span className="label-mono-sm warn-text" title="a newer server check no longer found this moment">outdated</span>}
          {!e.counted && <span className="muted-2 small">listed, not counted{infoReason(e) ? ` · ${infoReason(e)}` : ''}</span>}
        </div>
        {serverCheck && <div className="label-mono-sm muted-2">{serverCheck}</div>}
      </div>
      <div className="label-mono-sm muted">{fmtClock(e.started_at)}{e.duration_s != null ? ` · ${Math.round(e.duration_s)} s` : ''}{e.details?.length ? ` · ${e.details.length} chars` : ''}{e.details?.label ? ` · ${e.details.label}` : ''}{isServerEvent(e) && pct(e.details?.confidence) ? ` · confidence ${pct(e.details.confidence)}` : ''}</div>
      <div className="row gap-8">
        <JumpBtn jump={e.jump} onJump={onJump} label={`${eventLabel(e)} at ${fmtClock(e.started_at)}`} />
        {e.frame_urls?.length > 0 && <div className="frames">{e.frame_urls.map((u, i) => <img key={u} src={u} alt={`frame ${i - 3} s`} onClick={() => setZoom(u)} />)}</div>}
      </div>
      <div className="row gap-4" style={{ justifyContent: 'flex-end' }}>
        {e.counted && <>
          <Button size="sm" variant={e.review_status === 'confirmed' ? 'danger' : ''} onClick={() => onReview(e, e.review_status === 'confirmed' ? 'unreviewed' : 'confirmed')}>{e.review_status === 'confirmed' ? '✓ Confirmed' : 'Confirm'}</Button>
          <Button size="sm" variant={e.review_status === 'dismissed' ? 'primary' : 'ghost'} onClick={() => onReview(e, e.review_status === 'dismissed' ? 'unreviewed' : 'dismissed')}>{e.review_status === 'dismissed' ? '✓ Dismissed' : 'Dismiss'}</Button>
        </>}
      </div>
      {zoom && <Modal title="Frame" onClose={() => setZoom(null)}><img src={zoom} alt="" style={{ width: '100%', borderRadius: 12 }} /></Modal>}
    </div>
  )
}

function Transcript({ lines, onJump }) {
  const [open, setOpen] = useState(false)
  if (!lines?.length) return null
  return (
    <div className="cradle">
      <button className="btn ghost sm" onClick={() => setOpen(!open)}>{open ? '▾' : '▸'} Transcript · {lines.length} lines</button>
      {open && <div className="col gap-4 mt-8" style={{ maxHeight: 360, overflow: 'auto' }}>
        {lines.map((l, i) => (
          <div key={i} className="row top gap-8 small">
            <span className="label-mono-sm muted" style={{ width: 70 }}>{fmtClock(new Date(l.t * 1000).toISOString())}</span>
            <span className={`label-mono-sm ${l.role === 'candidate' ? 'primary-text' : 'warn-text'}`} style={{ width: 110 }}>{l.speaker}</span>
            <span className="grow">{l.text}</span>
            {l.jump && !l.jump.deleted && <button className="btn ghost sm" onClick={() => onJump(l.jump, `${l.speaker}: ${l.text.slice(0, 40)}`)}>▶</button>}
          </div>
        ))}
      </div>}
    </div>
  )
}

/** The Inspector's five criteria, 0–5 with the /100 value, each with quotes that jump to the recording (t − 2 s) — #17. */
function Criteria({ rep, onJump }) {
  const [md, setMd] = useState(false)
  const rows = (rep.criteria || []).filter((c) => c.assessed)
  const skipped = (rep.criteria || []).filter((c) => !c.assessed)
  if (!rows.length) return null
  return (
    <div className="col gap-8">
      <div className="row"><span className="caps">Criteria · AI grader, 0–5</span><span className="spacer" />
        {rep.overall_5 != null && <span className="label-mono-sm">overall {Number(rep.overall_5).toFixed(2)}/5 = {rep.score}/100{rep.pass_threshold != null && ` · threshold ${rep.pass_threshold}`}</span>}</div>
      <table className="table">
        <thead><tr><th>Criterion</th><th>Score</th><th>Rationale and evidence</th></tr></thead>
        <tbody>{rows.map((c) => (
          <tr key={c.key}>
            <td style={{ width: '22%' }}>{c.label || c.key}{c.weight != null && <div className="muted-2 small">weight {Math.round(c.weight * 100)}%</div>}</td>
            <td className="mono" style={{ width: '14%' }}>{Number(c.score).toFixed(1)}/5<div className="muted-2 small">{c.score_100}/100</div></td>
            <td className="small">
              <div className="muted">{c.rationale}</div>
              {c.evidence?.map((ev, j) => <div key={j} className="row top gap-8 mt-8"><i className="grow">“{ev.text}”</i>{ev.t != null && <JumpBtn jump={ev.jump} onJump={onJump} label={c.label} />}</div>)}
            </td>
          </tr>))}</tbody>
      </table>
      {skipped.length > 0 && <div className="small muted-2">Not assessed in this session: {skipped.map((c) => c.label || c.key).join(', ')}</div>}
      {rep.markdown && (rep.markdown.en || rep.markdown.vi) && (
        <div className="cradle">
          <button className="btn ghost sm" onClick={() => setMd(!md)}>{md ? '▾' : '▸'} Full AI report</button>
          {md && <div className="md mt-8 small"><ReactMarkdown remarkPlugins={[remarkGfm]}>{rep.markdown.vi || rep.markdown.en}</ReactMarkdown></div>}
        </div>
      )}
    </div>
  )
}

/** Phase 2 AI-led: what the candidate asked at the end. The AI said HR would reply by email. Opens for print. */
function CandidateQuestions({ p, onJump }) {
  const qs = candidateQuestionsOf(p)
  if (!qs.length) return null
  return (
    <details className="cradle" open data-print-open>
      <summary className="caps" style={{ cursor: 'pointer' }}>Candidate's questions · {qs.length}</summary>
      <div className="muted-2 small mt-8">The AI told the candidate HR will reply by email.</div>
      <div className="col gap-8 mt-8">
        {qs.map((q, i) => (
          <div key={i} className="row top gap-8 small">
            <span className="grow">{q.text}</span>
            {q.jump && !q.jump.deleted && <button className="btn ghost sm" onClick={() => onJump(q.jump, `Candidate's question: ${q.text.slice(0, 40)}`)}>▶</button>}
          </div>
        ))}
      </div>
    </details>
  )
}

/** The risk brain's view of one proctored phase (#33/#34): a level for HR to look at, its reasons, the findings with ▶
 *  (t − 5 s; a recording gap has no event but still a time) and what was checked. Rules only; it never decides. */
function RiskBlock({ risk, onJump }) {
  if (!risk) return null
  const cov = coverageText(risk.coverage)
  return (
    <div className="cradle col gap-8">
      <div className="row gap-8 wrap">
        <span className="caps">Integrity risk</span>
        <Pill tone={riskTone(risk.level)} dot>{riskLabel(risk.level)}</Pill>
        {risk.provisional && <Pill tone="ai" dot live>provisional: the server is still checking the video</Pill>}
        <span className="spacer" />
        <span className="muted-2 small">From fixed rules over the flagged moments; HR decides</span>
      </div>
      {risk.reasons?.length > 0 && <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>{risk.reasons.map((x) => <li key={x}>{x}</li>)}</ul>}
      {risk.findings?.length > 0 && (
        <div className="col gap-4">{risk.findings.map((f, i) => (
          <div key={`${f.rule}-${i}`} className="row gap-8 small">
            <Pill tone={findingTone(f)}>{riskLabel(f.level)}</Pill>
            <span className="label-mono-sm muted" style={{ width: 28 }}>{f.rule}</span>
            <span className="grow">{f.text}{f.event_ids?.length > 0 && <span className="muted-2"> · {f.event_ids.length} moment{f.event_ids.length > 1 ? 's' : ''}</span>}</span>
            {f.t != null && <JumpBtn jump={f.jump} onJump={onJump} label={f.text} />}
          </div>))}
        </div>
      )}
      {cov && <div className="muted-2 small">{cov}</div>}
    </div>
  )
}

function PhaseSection({ p, onJump, onReview, onBulk }) {
  const rep = p.report
  const { main: counted, info } = splitEvents(p.events)
  const integ = rep?.integrity
  const kinds = [...new Set(counted.map((e) => e.kind))]
  return (
    <Card className="col gap-16" caps={`Phase ${p.order} · ${p.mode.replace('_', ' ')}`} title={PHASE_TITLE[p.type]}
      actions={<div className="row gap-8">
        {p.state === 'skipped' ? <Pill tone="dim">skipped — {p.skipped_reason}</Pill> : <Pill tone={p.state === 'done' ? 'ok' : 'human'}>{p.state}</Pill>}
        {p.hr_decision && <Pill tone={p.hr_decision === 'pass' ? 'ok' : p.hr_decision === 'fail' ? 'danger' : 'human'}>HR: {p.hr_decision}</Pill>}
        {notProctored(p) && <Pill tone="dim">not proctored</Pill>}
        {!p.ai_assist && <Pill tone="dim">AI assistance off</Pill>}
      </div>}>
      <span id={`phase-${p.order}`} />
      {!rep ? <div className="muted small">{p.state === 'evaluating' ? 'Evaluating…' : 'No report yet.'}</div> : (
        <>
          <div className="grid-3">
            <Score value={rep.score} label={rep.source === 'off' ? 'score (no AI)' : `score · ${rep.source}`} />
            <div className="col gap-8 small">
              <p>{rep.summary}</p>
              {rep.verdict_hint && <div>AI hint: <Pill tone={rep.verdict_hint === 'pass' ? 'ok' : rep.verdict_hint === 'fail' ? 'danger' : 'human'}>{rep.verdict_hint}</Pill> <span className="muted-2">— HR decides</span></div>}
            </div>
            <div className="col gap-8 small">
              {p.hr_evaluation && <div><div className="caps">HR evaluation</div><p className="pre">{p.hr_evaluation}</p></div>}
              {!rep.criteria?.length && Object.entries(rep.competencies || {}).filter(([, v]) => v != null).map(([k, v]) => (
                <div key={k} className="row gap-8"><span className="label-mono-sm muted" style={{ width: 120 }}>{k.replace('_', ' ')}</span><div className="bar grow"><i style={{ width: `${v * 10}%` }} /></div><span className="label-mono-sm">{v}/10</span></div>
              ))}
            </div>
          </div>
          {(rep.strengths?.length > 0 || rep.concerns?.length > 0) && (
            <div className="grid-2 small">
              <div>{rep.strengths?.map((x) => <div key={x} className="ok-text">+ {x}</div>)}</div>
              <div>{rep.concerns?.map((x) => <div key={x} className="warn-text">− {x}</div>)}</div>
            </div>
          )}
          {p.oa_detail && (
            <div className="cradle col gap-8">
              <div className="caps">OA detail · quiz {p.oa_detail.quiz_pct ?? '—'}% · coding {p.oa_detail.coding_pct ?? '—'}%</div>
              {p.oa_detail.coding.map((c) => (
                <details key={c.task_id}>
                  <summary className="small" style={{ cursor: 'pointer' }}><b style={{ color: 'var(--text)' }}>{c.title}</b> · {LANG_LABEL[c.language]} · {c.passed}/{c.total} tests · {c.runs} runs{c.compile_error ? ' · compile error' : ''}</summary>
                  <pre className="md" style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 300 }}>{c.code || '(empty)'}</pre>
                </details>
              ))}
            </div>
          )}
          <Criteria rep={rep} onJump={onJump} />
          {rep.items?.length > 0 && (
            <table className="table">
              <thead><tr><th>Item</th><th>Score</th><th>Evidence</th></tr></thead>
              <tbody>{rep.items.map((it, i) => (
                <tr key={i}>
                  <td style={{ width: '34%' }}>{it.label}{it.tag && <span className="muted-2 small"> · {it.tag}</span>}
                    {it.followups?.map((f, j) => <div key={j} className="small muted mt-8">↳ follow-up: {f.question}{f.answer && <><br /><i>“{f.answer}”</i></>}</div>)}</td>
                  <td className="mono">{it.asked === false ? <span className="muted-2">not asked</span> : it.score ?? '—'}{it.asked !== false && it.score != null && '/10'}</td>
                  <td className="small">
                    <div className="muted">{it.comment}</div>
                    {it.evidence?.map((ev, j) => <div key={j} className="row top gap-8 mt-8"><i className="grow">“{ev.text}”</i>{ev.jump && <JumpBtn jump={ev.jump} onJump={onJump} label={it.label} />}</div>)}
                    {it.expected_missed?.length > 0 && <div className="warn-text mt-8">missed: {it.expected_missed.join('; ')}</div>}
                  </td>
                </tr>))}</tbody>
            </table>
          )}
          {rep.stations?.length > 0 && (
            <div className="col gap-8">
              <div className="caps">Stations</div>
              {rep.stations.map((st) => (
                <details key={st.order} className="cradle">
                  <summary style={{ cursor: 'pointer' }} className="row gap-8">
                    <span className="bubble" style={{ width: 26, height: 26, fontSize: 11 }}>S{st.order}</span>
                    <Pill tone={st.kind === 'coding' ? 'ai' : 'human'}>{st.kind}</Pill>
                    <b style={{ color: 'var(--text)' }}>{st.problem_title || (st.kind === 'qa' ? 'Questions & answers' : '—')}</b>
                    <span className="label-mono-sm muted">{st.duration_min}′ · {(st.present || []).join(', ')}</span>
                  </summary>
                  <div className="col gap-8 mt-8">
                    {st.notepad && <pre style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 280 }}>{st.notepad}</pre>}
                    {st.notes?.map((n, i) => <div key={i} className="small"><span className="warn-text label-mono-sm">{n.author}:</span> {n.text}</div>)}
                    {st.ai_comment && <div className="muted-2 small">{st.ai_comment}</div>}
                  </div>
                </details>
              ))}
            </div>
          )}
          {(rep.workspace?.editor?.text || rep.workspace?.whiteboard?.text) && (
            <details className="cradle">
              <summary className="caps" style={{ cursor: 'pointer' }}>Free workspace (opened during the call)</summary>
              {rep.workspace.editor?.text && <>
                <div className="label-mono-sm muted mt-8">Editor · {rep.workspace.editor.language} · last saved by {rep.workspace.editor.by}</div>
                <pre style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 280 }}>{rep.workspace.editor.text}</pre>
              </>}
              {rep.workspace.whiteboard?.text && <div className="label-mono-sm muted mt-8">Whiteboard used · {(() => { try { return JSON.parse(rep.workspace.whiteboard.text).length } catch { return '?' } })()} strokes · by {rep.workspace.whiteboard.by}</div>}
            </details>
          )}
          {rep.scorecards?.length > 0 && (
            <div className="grid-2">{rep.scorecards.map((c, i) => (
              <div key={i} className="cradle small col gap-4">
                <div className="row"><b style={{ color: 'var(--text)' }}>{c.author}</b><Pill tone={c.recommendation.includes('yes') ? 'ok' : 'danger'}>{c.recommendation.replace('_', ' ')}</Pill></div>
                {Object.entries(c.ratings).map(([k, v]) => <div key={k} className="label-mono-sm muted">{k.replace('_', ' ')}: {'●'.repeat(v)}{'○'.repeat(5 - v)}</div>)}
                {c.comment && <p className="muted">{c.comment}</p>}
              </div>))}</div>
          )}
        </>
      )}
      {!notProctored(p) && p.state !== 'skipped' && (
        <div className="col gap-8">
          <div className="row"><span className="caps grow">Integrity · {rep?.integrity_note || `${counted.length} moments`}</span>
            {integ?.server_checking && <Pill tone="ai" dot live>Checking video…</Pill>}
            {kinds.map((k) => <Button key={k} size="sm" variant="ghost" onClick={() => onBulk(p, k)}>Dismiss all “{KIND_LABEL[k]}”</Button>)}</div>
          <RiskBlock risk={integ?.risk} onJump={onJump} />
          {!integ?.risk && integ?.not_checked?.length > 0 && <div className="muted-2 small">Not checked: {notCheckedText(integ.not_checked)}</div>}
          {p.events.length === 0 ? <div className="muted-2 small">No moments flagged.</div> : <>
            {counted.length > 0 && <div className="rows">{counted.map((e) => <EventRow key={e.id} e={e} onJump={onJump} onReview={onReview} />)}</div>}
            {info.length > 0 && (
              <details data-print-open>
                <summary className="caps" style={{ cursor: 'pointer' }}>For information · {info.length}</summary>
                <div className="rows mt-8">{info.map((e) => <EventRow key={e.id} e={e} onJump={onJump} onReview={onReview} />)}</div>
              </details>
            )}
          </>}
        </div>
      )}
      <CandidateQuestions p={p} onJump={onJump} />
      <Transcript lines={p.transcript} onJump={onJump} />
      {p.recordings?.length > 0 && <div className="row wrap gap-8">{p.recordings.map((r, i) => <button key={r.id} className="btn sm ghost" onClick={() => onJump({ url: r.url, seek_s: 0, status: r.status }, `Recording part ${i + 1}`)}>▶ part {i + 1} · {r.status}</button>)}</div>}
    </Card>
  )
}

function Decision({ data, reload }) {
  const toast = useToast()
  const ask = useConfirm()
  const c = data.case
  const [d, setD] = useState(c.final_decision || 'hold')
  const [note, setNote] = useState(c.final_note || '')
  const [dlg, setDlg] = useState(false)
  const last = data.decisions.find((x) => x.completed)
  return (
    <Card caps="HR decision" title={c.completed_at ? `Completed · ${c.final_decision}` : 'Decision'} raised
      actions={c.completed_at && <Button size="sm" onClick={async () => { const reason = (await ask({ title: 'Reopen this case?', input: { label: 'Why reopen it? (logged)', required: true }, confirmLabel: 'Reopen' }))?.trim(); if (reason) { try { await hr.post(`/cases/${c.id}/reopen`, { reason }); reload() } catch (e) { toast(errText(e), true) } } }}>Reopen case</Button>}>
      {!c.completed_at ? (
        <div className="col gap-12">
          <Segmented value={d} onChange={setD} options={[['hire', 'Hire'], ['reject', 'Reject'], ['hold', 'Hold']]} />
          <Field label={`Internal note${d === 'reject' ? ' (required)' : ''} — never mailed`}><textarea className="textarea" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
          <div className="row">
            <Button onClick={async () => { try { await hr.post(`/cases/${c.id}/decision`, { decision: d, note }); toast('Decision saved (no mail sent)'); reload() } catch (e) { toast(errText(e), true) } }}>Save</Button>
            <Button variant="primary" disabled={d === 'hold'} onClick={() => setDlg(true)}>Complete…</Button>
          </div>
        </div>
      ) : (
        <div className="col gap-8 small">
          <div>Outcome mail: <span className={last?.mail_status === 'sent' ? 'ok-text' : 'warn-text'}>{last?.mail_status || '—'}</span> {last?.mail_sent_at && fmtTime(last.mail_sent_at)}</div>
          {last?.mail_status?.startsWith('failed') && <Button size="sm" onClick={async () => { const r = await hr.post(`/cases/${c.id}/complete/resend`); toast(`Mail ${r.mail_status}`); reload() }}>Resend</Button>}
        </div>
      )}
      <details className="mt-16"><summary className="caps" style={{ cursor: 'pointer' }}>History · {data.decisions.length}</summary>
        <div className="col gap-4 mt-8">{data.decisions.map((x) => <div key={x.id} className="label-mono-sm muted">{fmtTime(x.decided_at)} · {x.decision}{x.completed ? ' · COMPLETED' : ''}{x.mail_status ? ` · mail ${x.mail_status}` : ''}{x.note ? ` — ${x.note}` : ''}</div>)}</div>
      </details>
      {dlg && <CompleteDialog caseId={c.id} initial={d === 'reject' ? 'reject' : 'hire'} initialNote={note} onClose={() => setDlg(false)} onDone={() => { setDlg(false); reload() }} />}
    </Card>
  )
}

// ?phase=N shows only that phase's report (tabs switch phases); no ?phase = the final report over all phases.
const PHASE_TONE = (p) => p.state === 'skipped' ? 'skip' : p.hr_decision === 'pass' ? 'done' : p.hr_decision === 'fail' ? 'fail' : ''

function ReportTabs({ id, phases, current }) {
  return (
    <nav className="tabs" aria-label="Report">
      <Link to={`/interviews/${id}/report`} className={current == null ? 'on' : ''} aria-current={current == null ? 'page' : undefined}>Final</Link>
      {phases.map((p) => (
        <Link key={p.id} to={`/interviews/${id}/report?phase=${p.order}`} className={current === p.order ? 'on' : ''} aria-current={current === p.order ? 'page' : undefined}>
          P{p.order} {PHASE_TITLE[p.type]}
          <span className="sub">{p.hr_decision || STATE_LABEL[p.state] || p.state}</span>
          {PHASE_TONE(p) === 'done' && <Icon name="check" size={12} />}
        </Link>
      ))}
    </nav>
  )
}

export default function FinalReport() {
  const { id } = useParams()
  const toast = useToast()
  const ask = useConfirm()
  const [params] = useSearchParams()
  const { hash } = useLocation()
  const [data, setData] = useState(null)
  const [video, setVideo] = useState(null)
  const load = useCallback(() => hr.get(`/cases/${id}/report`).then(setData).catch((e) => toast(errText(e), true)), [id]) // eslint-disable-line
  useEffect(() => { load() }, [load])
  useHrEvents(() => load(), id) // any live event reloads: report_ready, and integrity_updated after the server video check
  useEffect(() => { // Export PDF: the "For information" groups print open, then go back to how HR left them
    let restore = null
    const before = () => { restore = openForPrint(document.querySelectorAll('details[data-print-open]')) }
    const after = () => { restore?.(); restore = null }
    window.addEventListener('beforeprint', before)
    window.addEventListener('afterprint', after)
    return () => { window.removeEventListener('beforeprint', before); window.removeEventListener('afterprint', after) }
  }, [])
  const review = async (e, status) => { try { await hr.patch(`/sessions/${e.session_id}/integrity/${e.id}`, { review_status: status }); load() } catch (x) { toast(errText(x), true) } }
  const bulk = async (p, kind) => { const note = await ask({ title: `Dismiss every “${KIND_LABEL[kind]}” in Phase ${p.order}?`, input: { label: 'Note (optional)' }, confirmLabel: 'Dismiss all' }); if (note !== null) { await hr.post(`/sessions/${p.id}/integrity/review`, { kind, review_status: 'dismissed', note }); load() } }
  const asked = +params.get('phase') || null
  const phase = asked && data?.phases.find((p) => p.order === asked)
  useEffect(() => { // old links: …/report#phase-N scroll to that section once it is rendered
    if (data && hash.startsWith('#phase-')) document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' })
  }, [data, hash])
  if (!data) return <div className="page"><div className="skeleton" style={{ height: 300 }} /></div>
  const c = data.case
  const r = data.rollup
  const onJump = (jump, title) => setVideo({ jump, title })
  if (phase) {
    const strip = data.integrity_strip.filter((e) => e.phase === phase.order)
    return (
      <div className="page">
        <div className="page-head">
          <div className="grow"><Link to={`/interviews/${c.id}?phase=${phase.order}`} className="label-mono-sm muted"><Icon name="arrowLeft" size={12} /> {c.candidate_name}</Link><h1 className="mt-8">Phase {phase.order} report · {PHASE_TITLE[phase.type]}</h1><div className="muted">{c.candidate_name} · {c.position}</div></div>
          <Button onClick={() => window.print()}>Export PDF</Button>
        </div>
        <ReportTabs id={c.id} phases={data.phases} current={phase.order} />
        <div className="col gap-16">
          {strip.length > 0 && (
            <Card caps="Integrity strip" title={`${strip.length} moment${strip.length > 1 ? 's' : ''} in this phase`}>
              <div className="row wrap gap-4">{strip.map((e) => (
                <button key={e.id} className={`pill ${e.review_status === 'confirmed' ? 'danger' : e.review_status === 'dismissed' ? 'dim' : 'human'}`} style={{ cursor: 'pointer' }} onClick={() => e.jump && onJump(e.jump, eventLabel(e))}>
                  {eventLabel(e)} · {fmtClock(e.started_at)}{isStale(e) ? ' · outdated' : ''}
                </button>))}</div>
            </Card>
          )}
          <PhaseSection p={phase} onJump={onJump} onReview={review} onBulk={bulk} />
          <div className="row">
            <span className="muted small">{phase.hr_decision ? <>HR decision: <b className="name">{phase.hr_decision}</b></> : 'No HR decision on this phase yet.'}</span>
            <span className="spacer" />
            {!c.completed_at && <Link className="btn sm primary" to={`/interviews/${c.id}?phase=${phase.order}`}>Decide on the case page<Icon name="arrowRight" size={14} /></Link>}
          </div>
        </div>
        {video && <VideoModal jump={video.jump} title={video.title} onClose={() => setVideo(null)} />}
      </div>
    )
  }
  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><Link to={`/interviews/${c.id}`} className="label-mono-sm muted"><Icon name="arrowLeft" size={12} /> {c.candidate_name}</Link><h1 className="mt-8">Final report · {c.candidate_name}</h1><div className="muted">{c.position}</div></div>
        <Button onClick={() => window.print()}>Export PDF</Button>
      </div>
      <ReportTabs id={c.id} phases={data.phases} current={null} />
      <div className="split">
        <div className="col gap-16">
          <Card caps="AI summary · all phases" title={r ? `Recommendation: ${r.recommendation}` : 'No roll-up yet'} raised
            actions={<div className="row gap-8">
              {data.rollup_status === 'pending' && <Pill tone="ai" dot live>generating</Pill>}
              {data.rollup_stale && <Pill tone="human">out of date</Pill>}
              <Button size="sm" onClick={async () => { await hr.post(`/cases/${c.id}/rollup`); toast('Refreshing…'); load() }}><Icon name="refresh" size={14} />Refresh</Button>
            </div>}>
            {r ? <div className="col gap-8">
              <p>{r.summary}</p>
              {r.risk_level && (
                <div className="row gap-8 wrap small">
                  <span className="caps">Integrity risk · highest phase</span>
                  <Pill tone={riskTone(r.risk_level)} dot>{riskLabel(r.risk_level)}</Pill>
                  {r.risk_high_unreviewed > 0 && <span className="warn-text">{r.risk_high_unreviewed} high-risk moment{r.risk_high_unreviewed > 1 ? 's' : ''} not reviewed</span>}
                </div>
              )}
              {r.risks?.length > 0 && <div className="col gap-4">{r.risks.map((x) => <div key={x} className="warn-text small">⚠ {x}</div>)}</div>}
              <div className="label-mono-sm muted">Integrity: {r.integrity_overview} · generated {fmtTime(r.generated_at)} · {r.source}</div>
              <div className="muted-2 small">The AI suggests; HR decides.</div>
            </div> : <div className="muted small">It is generated automatically after each phase completes.</div>}
          </Card>
          {data.integrity_strip.length > 0 && (
            <Card caps="Case integrity strip" title={`${data.integrity_strip.length} moments across the proctored phases`}>
              <div className="row wrap gap-4">{data.integrity_strip.map((e) => (
                <button key={e.id} className={`pill ${e.review_status === 'confirmed' ? 'danger' : e.review_status === 'dismissed' ? 'dim' : 'human'}`} style={{ cursor: 'pointer' }} onClick={() => e.jump && setVideo({ jump: e.jump, title: eventLabel(e) })}>
                  P{e.phase} · {eventLabel(e)} · {fmtClock(e.started_at)}{isStale(e) ? ' · outdated' : ''}
                </button>))}</div>
            </Card>
          )}
          {data.phases.map((p) => <PhaseSection key={p.id} p={p} onJump={onJump} onReview={review} onBulk={bulk} />)}
        </div>
        <div className="col gap-16 sticky"><Decision data={data} reload={load} /></div>
      </div>
      {video && <VideoModal jump={video.jump} title={video.title} onClose={() => setVideo(null)} />}
    </div>
  )
}
