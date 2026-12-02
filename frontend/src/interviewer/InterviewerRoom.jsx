// Interviewer room (SOW-06 §4, SOW-05 §4): call, stations + bank picker (Phase 3), question checklist
// (Phase 2 human), own notes per station, live integrity feed (Phase 3), End → scorecard.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { RoomEvent } from 'livekit-client'
import { client, errText } from '../lib/api.js'
import { fmtClock, KIND_LABEL, LANG_LABEL, mmss } from '../lib/format.js'
import { flagTitle } from '../lib/integrity.js'
import { PHASE_TITLE } from '../lib/phase.js'
import { speechLang } from '../lib/media.js'
import { useTranscriptPoster } from '../lib/speech.js'
import { CallControls, CallStage, isCandidate, remotes, useData, useLiveKit } from '../components/CallStage.jsx'
import Notepad from '../components/Notepad.jsx'
import { useScratch, useWorkspaceState, Workspace, WorkspaceButton } from '../components/Workspace.jsx'
import { Button, Empty, Logo, Modal, Pill, Segmented, Spinner, useToast } from '../components/ui.jsx'
import { StatusPage } from '../candidate/CandidateEntry.jsx'

const Md = ({ children }) => <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{children || ''}</ReactMarkdown></div>
const COMPETENCIES = [['communication', 'Communication'], ['problem_solving', 'Problem solving'], ['technical_depth', 'Technical depth'], ['collaboration', 'Collaboration']]
const RECS = [['strong_no', 'Strong no'], ['no', 'No'], ['yes', 'Yes'], ['strong_yes', 'Strong yes']]
const ENDED = ['evaluating', 'done', 'canceled', 'skipped']
const dur = (a, b) => mmss(((b ? new Date(b) : new Date()) - new Date(a)) / 1000)

function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(id) }, [ms])
  return now
}

function Stations({ segments, current, onReopen, disabled }) {
  useNow()
  if (!segments.length) return <p className="small muted">No station yet — the call counts as one Q&amp;A station until you switch or show a problem.</p>
  return (
    <ol className="stations">
      {segments.map((g) => (
        <li key={g.id} className={g.id === current?.id ? 'on' : ''}>
          <span className={g.ended_at ? 'ok-text' : 'primary-text'} aria-hidden="true">{g.ended_at ? '✓' : '▶'}</span>
          <span className="label-mono-sm">S{g.order}</span>
          <span className="grow st-title">{g.kind === 'coding' ? (g.problem?.title || 'Coding') : 'Q&A'}</span>
          <span className="label-mono-sm muted">{dur(g.started_at, g.ended_at)}</span>
          {g.ended_at && onReopen && <button className="btn sm ghost" disabled={disabled} onClick={() => onReopen(g)} title="Re-open this station with its notepad">Re-open</button>}
        </li>
      ))}
    </ol>
  )
}

function BankPicker({ api, sid, onShow, disabled }) {
  const [list, setList] = useState(null)
  const [note, setNote] = useState(null)
  const [f, setF] = useState({ topic: '', difficulty: '', language: '' })
  const [sel, setSel] = useState('')
  const [preview, setPreview] = useState(false)
  useEffect(() => {
    api.get(`/room/${sid}/bank`).catch((e) => (e.status === 404 ? api.get('/bank/problems?kind=dsa') : Promise.reject(e)))
      .then(setList).catch((e) => { setList([]); setNote(e.status === 403 ? 'The problem bank is not available to this link.' : errText(e)) })
  }, [api, sid])
  if (!list) return <div className="skeleton" style={{ height: 38 }} />
  const uniq = (k) => [...new Set(list.flatMap((p) => (k === 'language' ? p.languages || [] : [p[k]])).filter(Boolean))]
  const shown = list.filter((p) => (!f.topic || p.topic === f.topic) && (!f.difficulty || p.difficulty === f.difficulty) && (!f.language || (p.languages || []).includes(f.language)))
  const p = list.find((x) => x.ref === sel)
  const filt = (k, label, opts) => (
    <select className="select sm-select" value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} aria-label={label}>
      <option value="">{label}</option>{opts.map((o) => <option key={o} value={o}>{k === 'language' ? LANG_LABEL[o] || o : o}</option>)}
    </select>
  )
  return (
    <div className="col gap-8">
      <span className="caps">Bank</span>
      {note && <p className="small warn-text">{note}</p>}
      <div className="filters">{filt('topic', 'Topic', uniq('topic'))}{filt('difficulty', 'Level', uniq('difficulty'))}{filt('language', 'Lang', uniq('language'))}</div>
      <select className="select" value={sel} onChange={(e) => setSel(e.target.value)} aria-label="Problem">
        <option value="">{shown.length ? `Pick a problem (${shown.length})` : 'No problem matches'}</option>
        {shown.map((x) => <option key={x.ref} value={x.ref}>{x.title}{x.difficulty ? ` · ${x.difficulty}` : ''}</option>)}
      </select>
      <div className="row gap-8">
        <Button size="sm" variant="ghost" disabled={!p} onClick={() => setPreview(true)}>Preview</Button>
        <Button size="sm" variant="primary" className="grow" disabled={!p || disabled} onClick={() => onShow(p)}>Show problem</Button>
      </div>
      {preview && p && (
        <Modal wide title={p.title} caps={[p.topic, p.difficulty].filter(Boolean).join(' · ')} onClose={() => setPreview(false)}
          footer={<><Button onClick={() => setPreview(false)}>Close</Button><Button variant="primary" disabled={disabled} onClick={() => { setPreview(false); onShow(p) }}>Show to the candidate</Button></>}>
          <Md>{p.statement}</Md>
          {p.samples?.length > 0 && <div className="mt-16">{p.samples.map((s, i) => (
            <div key={i} className="sample"><div><span className="caps">Input</span><pre className="test-out">{s.stdin}</pre></div><div><span className="caps">Output</span><pre className="test-out">{s.stdout}</pre></div></div>
          ))}</div>}
        </Modal>
      )}
    </div>
  )
}

function Checklist({ questions, asked, onToggle, readOnly }) {
  if (!questions.length) return <p className="small muted">No questions were set for this screening.</p>
  return (
    <ul className="checklist">
      {questions.map((q, i) => (
        <li key={q.id} className={asked[q.id] ? 'done' : ''}>
          <label className="check top">
            <input type="checkbox" checked={!!asked[q.id]} disabled={readOnly} onChange={(e) => onToggle(q.id, e.target.checked)} />
            <span className="grow">
              <span className="label-mono-sm muted">Q{i + 1}</span> {q.text}
              {q.must_ask && <> <Pill tone="human">must ask</Pill></>}
              {q.expected && <details className="small muted mt-8"><summary>Expected</summary><span className="pre">{q.expected}</span></details>}
            </span>
          </label>
        </li>
      ))}
    </ul>
  )
}

const AI_STATE = {
  scheduled: 'waiting for the candidate', precheck: 'mic check', in_qa: 'questions', in_closing: "candidate's questions",
  disconnected: 'candidate left — waiting', awaiting_hr: 'paused — HR decides', evaluating: 'grading', completed: 'graded',
  failed: 'failed — HR decides', canceled: 'canceled',
}
const HRQ_STATUS = { queued: 'queued', asked: 'asked', not_reached: 'not reached' }

/** Phase 2 AI-led by voice, HR side (#16): the AI's state and progress, HR's own questions, notices. */
function VoicePanel({ api, sid, voice, questions, room, isHr }) {
  const toast = useToast()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [live, setLive] = useState(null) // ui:hr_questions items from the worker (HR-only channel)
  useNow()
  // The worker publishes its HR-only messages without a topic (undefined or "" depending on the SDK), so not via useData.
  useEffect(() => {
    if (!room) return undefined
    const dec = new TextDecoder()
    const h = (payload, p, _kind, topic) => {
      if (topic || !p?.identity?.startsWith('agent-')) return
      try {
        const m = JSON.parse(dec.decode(payload))
        if (m.type === 'ui:hr_questions') setLive(m.items || [])
        // ui:proctor_* are ignored: in a proctored Phase 2 the worker's marks reach the report through the backend (#28);
        // no live alert in Phase 2
      } catch { /* not JSON */ }
    }
    room.on(RoomEvent.DataReceived, h)
    return () => room.off(RoomEvent.DataReceived, h)
  }, [room])
  const progress = voice?.progress
  const cur = (progress?.parts || []).find((x) => x.status === 'current')
  const left = progress?.deadline ? progress.deadline - Date.now() / 1000 : null
  const add = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      const r = await api.post(`/room/${sid}/hr-questions`, { text })
      setText('')
      if (r.hr_questions) setLive(r.hr_questions)
      toast('Question queued — the AI asks it after the current one')
    } catch (er) {
      const why = er.detail?.rejected?.[0]?.reason || er.detail?.rejected?.[0] || errText(er)
      toast(`Not added: ${typeof why === 'string' ? why : JSON.stringify(why)}`, true)
    } finally { setBusy(false) }
  }
  const mine = live || Object.entries(voice?.hr_questions || {}).map(([id, t]) => ({ id, text: t, status: 'queued' }))
  return (
    <section className="col gap-8">
      <div className="row"><span className="caps">AI interviewer</span><span className="spacer" />
        <Pill tone={voice?.state === 'awaiting_hr' || voice?.state === 'failed' ? 'danger' : 'ai'} dot live={['in_qa', 'in_closing'].includes(voice?.state)}>{AI_STATE[voice?.state] || voice?.state || 'not started'}</Pill></div>
      {cur && <div className="small muted">{cur.phase === 'closing' ? "Candidate's questions" : cur.index ? `Question ${cur.index} of ${cur.total}` : 'Greeting'}{left != null && left > 0 && ` · ${mmss(left)} left`}{voice?.timer_warning === '2m_left' && ' · 2 minutes left'}</div>}
      <ul className="checklist">
        {questions.map((q, i) => (
          <li key={q.id} className={(cur?.phase === 'qa' && i < (cur.index || 0) - 1) || cur?.phase === 'closing' ? 'done' : ''}>
            <span className="label-mono-sm muted">Q{i + 1}</span> {q.text}{q.must_ask && <> <Pill tone="human">must ask</Pill></>}
          </li>
        ))}
      </ul>
      {isHr && <>
        <div className="caps mt-8">Your questions ({mine.length}/5)</div>
        {mine.map((q) => <div key={q.id} className="small row gap-8"><Pill tone="dim">{HRQ_STATUS[q.status] || q.status}</Pill><span className="grow">{q.text}</span></div>)}
        <form className="col gap-8" onSubmit={add}>
          <textarea className="textarea" rows={2} maxLength={500} placeholder="Add a question for the AI to ask" value={text} onChange={(e) => setText(e.target.value)} disabled={busy || !['in_qa', 'precheck', 'scheduled'].includes(voice?.state)} />
          <Button size="sm" variant="primary" loading={busy} disabled={text.trim().length < 3 || mine.length >= 5 || !['in_qa', 'precheck', 'scheduled'].includes(voice?.state)}>Add question</Button>
        </form>
      </>}
      {voice?.notices?.length > 0 && <div className="col gap-4 mt-8">{voice.notices.slice(-4).map((n, i) => <div key={i} className="small muted">{n.ts ? fmtClock(new Date(n.ts * 1000).toISOString()) : ''} · {n.message || n.kind}</div>)}</div>}
    </section>
  )
}

function Integrity({ api, sid, enabled }) {
  const [data, setData] = useState(null)
  useEffect(() => {
    if (!enabled) return
    const load = () => api.get(`/room/${sid}/integrity`).then(setData).catch(() => {})
    load()
    const id = setInterval(load, 5000)
    return () => clearInterval(id)
  }, [api, sid, enabled])
  const alert = enabled ? data?.risk_alert : null
  const flagged = !!alert
  useEffect(() => { // "(!) " in the tab title while the phase needs attention; no sound, no popup
    if (!flagged) return undefined
    document.title = flagTitle(document.title, true)
    return () => { document.title = flagTitle(document.title, false) }
  }, [flagged])
  if (!enabled) return null
  if (data && !data.proctored) return <p className="small muted">Phase 2 is not proctored.</p>
  const evs = (data?.events || []).slice().reverse()
  const counted = evs.filter((e) => e.counted && e.review_status !== 'dismissed').length
  return (
    <section className="card tight">
      <div className="row mb-8"><span className="caps">Integrity</span>{alert && <Pill tone="danger">Needs attention</Pill>}<Pill tone={counted ? 'human' : 'ok'}>{counted} flagged</Pill><span className="spacer" /><span className="small muted-2">for review — nothing is shown to the candidate</span></div>
      {alert && <div className="alert danger mb-8"><span>{alert.text}</span></div>}
      {!data ? <div className="skeleton" style={{ height: 24 }} /> : evs.length === 0 ? <p className="small muted">No signals so far.</p> : (
        <ul className="feed">
          {evs.slice(0, 30).map((e) => (
            <li key={e.id} className={e.counted ? '' : 'dim'}>
              <span className="label-mono-sm muted">{fmtClock(e.started_at)}</span>
              <Pill tone={e.severity === 'high' ? 'danger' : e.severity === 'medium' ? 'human' : 'dim'}>{KIND_LABEL[e.kind] || e.kind}</Pill>
              <span className="small muted grow">
                {e.details?.inventory ? 'devices at join (not counted)' : e.details?.detector ? `${e.details.detector} — not checked` : e.details?.key || e.details?.note || ''}
                {e.details?.length ? ` ${e.details.length} chars` : ''}
              </span>
              <span className="label-mono-sm muted-2">{e.duration_s != null ? `${e.duration_s}s` : e.ended_at ? '' : 'ongoing'}{e.frames ? ` · ${e.frames} frames` : ''}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function Notes({ api, sid, me, notes, segmentId, segments, readOnly }) {
  const mine = notes.find((n) => n.participant_id === me.id && (n.segment_id || null) === (segmentId || null))
  const [text, setText] = useState(mine?.text || '')
  const [state, setState] = useState('')
  const pending = useRef(null)
  const flush = useCallback(() => { if (pending.current) { const p = pending.current; pending.current = null; clearTimeout(p.t); p.run() } }, [])
  useEffect(() => { flush(); setText(mine?.text || ''); setState('') }, [segmentId]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => flush, [flush])
  const change = (v) => {
    setText(v); setState('saving…')
    clearTimeout(pending.current?.t)
    const seg = segmentId || null
    const run = () => api.put(`/room/${sid}/notes`, { segment_id: seg, text: v }).then(() => setState('saved')).catch((e) => setState(`not saved: ${errText(e)}`))
    pending.current = { run, t: setTimeout(() => { pending.current = null; run() }, 1000) }
  }
  const segLabel = (id) => { const g = segments.find((x) => x.id === id); return g ? `S${g.order}` : 'call' }
  const others = notes.filter((n) => n.participant_id !== me.id && n.text?.trim())
  return (
    <div className="col gap-8">
      <div className="row"><span className="caps">Notes (mine){segmentId ? ` · ${segLabel(segmentId)}` : ''}</span><span className="spacer" /><span className="small muted-2" aria-live="polite">{state}</span></div>
      {!readOnly && <textarea className="textarea" rows={6} value={text} onChange={(e) => change(e.target.value)} placeholder="Private to the interview panel — the candidate never sees notes." />}
      {others.length > 0 && <>
        <span className="caps mt-8">Others</span>
        {others.map((n) => <div key={n.id} className="cradle small"><div className="label-mono-sm muted mb-8">{n.author} · {segLabel(n.segment_id)}</div><div className="pre">{n.text}</div></div>)}
      </>}
    </div>
  )
}

function Scorecard({ api, sid, initial, onClose, onSaved }) {
  const [ratings, setRatings] = useState(initial?.ratings || {})
  const [rec, setRec] = useState(initial?.recommendation || '')
  const [comment, setComment] = useState(initial?.comment || '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const complete = COMPETENCIES.every(([k]) => ratings[k]) && rec
  const save = async () => {
    setBusy(true); setErr(null)
    try { await api.put(`/room/${sid}/scorecard`, { ratings, recommendation: rec, comment }); onSaved() } catch (e) { setErr(errText(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title="Your scorecard" caps="Phase 3 · private to HR and the panel" onClose={onClose}
      footer={<><Button onClick={onClose}>Later</Button><Button variant="primary" disabled={!complete} loading={busy} onClick={save}>Submit scorecard</Button></>}>
      <div className="col gap-16">
        {COMPETENCIES.map(([k, label]) => (
          <div key={k} className="rating-row">
            <span>{label}</span>
            <div className="rating" role="radiogroup" aria-label={label}>
              {[1, 2, 3, 4, 5].map((v) => (
                <button key={v} type="button" role="radio" aria-checked={ratings[k] === v} className={ratings[k] === v ? 'on' : ''} onClick={() => setRatings({ ...ratings, [k]: v })}>{v}</button>
              ))}
            </div>
          </div>
        ))}
        <div className="rating-row"><span>Recommendation</span><Segmented value={rec} options={RECS} onChange={setRec} /></div>
        <label className="field"><span>Comment</span><textarea className="textarea" rows={4} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="What stood out — evidence for HR." /></label>
        {err && <div className="alert danger"><span>{err}</span></div>}
      </div>
    </Modal>
  )
}

export default function InterviewerRoom({ sid, token, onInvalid }) {
  const api = useMemo(() => client(token), [token])
  const toast = useToast()
  const [info, setInfo] = useState(null)
  const [err, setErr] = useState(null)
  const [seedFor, setSeedFor] = useState(null)
  const [busy, setBusy] = useState(false)
  const [confirmEnd, setConfirmEnd] = useState(false)
  const [scoring, setScoring] = useState(false)
  const [scored, setScored] = useState(false)
  const [tab, setTab] = useState('problem')
  const notepadApi = useRef(null)
  useNow() // ticks the call timer

  const load = useCallback(() => api.get(`/room/${sid}`).then((r) => { setInfo(r); setErr(null) }).catch(setErr), [api, sid])
  useEffect(() => { load(); const id = setInterval(load, 5000); return () => clearInterval(id) }, [load])

  const s = info?.session
  const voice = s?.type === 'screening' && s?.mode === 'ai_led' ? s.voice : null // AI-led by voice: HR listens in the room
  const callPhase = s && (!!voice?.session_id || !(s.type === 'oa' || (s.type === 'screening' && s.mode === 'ai_led')))
  const hidden = !!info?.me?.hidden
  const phase3 = s?.type === 'interview'
  const ended = s && ENDED.includes(s.status)
  const running = s?.status === 'in_progress'
  const { room, state, error, send } = useLiveKit({ sid, token, enabled: !!callPhase && !ended, publish: !hidden })
  useTranscriptPoster({ sid, token, enabled: !!room && !hidden && running, lang: speechLang(info?.language) })
  const [ws, setWs] = useWorkspaceState(room)
  const scratch = useScratch({ room, sid, token, canSave: !hidden })

  useData(room, 'ui', (m) => {
    if (m.type === 'station') setInfo((i) => i && { ...i, segments: [...i.segments.filter((g) => g.id !== m.segment.id).map((g) => (g.ended_at ? g : { ...g, ended_at: m.segment.started_at })), m.segment] })
    if (m.type === 'ended') load()
  })

  const segments = info?.segments || []
  const current = segments.find((g) => !g.ended_at) || null
  const coding = current?.kind === 'coding'
  useEffect(() => { if (coding) setTab('problem') }, [current?.id, coding])
  useEffect(() => { if (ws.open) setTab('workspace') }, [ws.open, ws.tool])

  if (err) {
    if ([401, 403].includes(err.status)) {
      return <StatusPage tone="danger" icon="!" title="You can no longer join this call" actions={<Button onClick={onInvalid}>Join again</Button>}>{err.detail === 'link_revoked' ? 'HR removed your invitation.' : 'Your session expired.'}</StatusPage>
    }
    if (!info) return <StatusPage tone="danger" icon="!" title="Could not load the room" actions={<Button onClick={load}>Try again</Button>}>{errText(err)}</StatusPage>
  }
  if (!info) return <div className="full-center"><Spinner /></div>

  const presentNames = () => {
    const names = remotes(room).filter((p) => !isCandidate(p)).map((p) => p.name || p.identity)
    if (!hidden) names.push(info.me.name)
    return [...new Set(names)]
  }
  const openStation = async (body) => {
    setBusy(true)
    try {
      const snap = current && notepadApi.current?.segmentId === current.id ? notepadApi.current.snapshot() : undefined
      const r = await api.post(`/room/${sid}/segments`, { ...body, present: presentNames(), close_notepad: snap })
      setSeedFor(r.segment.id)
      setInfo((i) => ({ ...i, segments: r.segments }))
      send('ui', { type: 'station', segment: r.segment })
    } catch (e) { toast(errText(e), true) } finally { setBusy(false) }
  }
  const toggleAsked = (qid, on) => {
    setInfo((i) => { const a = { ...i.asked }; if (on) a[qid] = Date.now() / 1000; else delete a[qid]; return { ...i, asked: a } })
    api.put(`/room/${sid}/questions/${qid}/asked`, { asked: on }).catch((e) => toast(errText(e), true))
  }
  const endCall = async () => {
    setBusy(true)
    try {
      if (current && notepadApi.current?.segmentId === current.id) await api.put(`/room/${sid}/segments/${current.id}/notepad`, notepadApi.current.snapshot()).catch(() => {})
      await api.post(`/room/${sid}/end`)
      send('ui', { type: 'ended' })
      setConfirmEnd(false)
      await load()
      if (phase3 && !hidden) setScoring(true)
    } catch (e) { toast(errText(e), true) } finally { setBusy(false) }
  }

  const title = `${PHASE_TITLE[s.type]} · ${info.candidate_name}`
  const scorecard = scoring && <Scorecard api={api} sid={sid} initial={info.my_scorecard} onClose={() => setScoring(false)} onSaved={() => { setScoring(false); setScored(true); load(); toast('Scorecard saved') }} />

  if (ended) {
    const canScore = phase3 && !hidden
    return (
      <>
        <StatusPage title="The interview has ended" actions={canScore && <Button variant="primary" onClick={() => setScoring(true)}>{info.my_scorecard || scored ? 'Edit my scorecard' : 'Fill in my scorecard'}</Button>}>
          {canScore ? (info.my_scorecard || scored ? 'Thank you — your scorecard is saved. HR will see it on the report.' : 'Please give your scorecard while the interview is fresh.') : 'Thank you. HR will review the report.'}
        </StatusPage>
        {scorecard}
      </>
    )
  }

  const mustLeft = (info.questions || []).filter((q) => q.must_ask && !info.asked[q.id])
  const both = coding && ws.open
  const showProblem = coding && (!both || tab === 'problem')
  const showWs = ws.open && (!both || tab === 'workspace')
  const readOnly = hidden

  return (
    <div className="app">
      <header className="topbar">
        <Logo />
        <span className="muted-2">/</span>
        <span className="label-mono muted ellipsis">{title}</span>
        {running && room && remotes(room).some(isCandidate) && <span className="rec"><i className="dot" />REC</span>}
        {hidden && <Pill tone="dim">hidden observer</Pill>}
        <div className="spacer" />
        {running ? <span className="timer" title="Time since the call started">{dur(s.started_at, null)}</span> : <Pill tone="human">waiting for the candidate</Pill>}
        <span className="label-mono-sm muted-2">{s.duration_min} min planned</span>
        {!readOnly && !voice && <Button variant="danger" disabled={!running} onClick={() => setConfirmEnd(true)}>End interview</Button>}
      </header>
      <div className="room">
        <aside className="room-side">
          {phase3 && (
            <section className="col gap-8">
              <span className="caps">Stations</span>
              <Stations segments={segments} current={current} disabled={!running || busy} onReopen={readOnly ? null : (g) => openStation({ reopen: g.id })} />
              {!readOnly && <>
                <Segmented value={current?.kind || 'qa'} disabled={!running || busy}
                  options={[['qa', 'QA'], ['coding', 'Coding']]} onChange={(k) => k !== (current?.kind || 'qa') && openStation({ kind: k })} />
                <BankPicker api={api} sid={sid} disabled={!running || busy} onShow={(p) => openStation({ kind: 'coding', problem_ref: p.ref })} />
                {!running && <p className="small muted-2">Stations start when the candidate has joined.</p>}
              </>}
            </section>
          )}
          {voice && <VoicePanel api={api} sid={sid} voice={info.voice || voice} questions={info.questions || []} room={room} isHr={!!info.voice} />}
          {s.type === 'screening' && !voice && (
            <section className="col gap-8">
              <div className="row"><span className="caps">Questions</span><span className="spacer" /><span className="label-mono-sm muted">{Object.keys(info.asked).length} / {info.questions.length} asked</span></div>
              <Checklist questions={info.questions} asked={info.asked} onToggle={toggleAsked} readOnly={readOnly} />
            </section>
          )}
          <div className="divider" style={{ margin: 0 }} />
          <Notes api={api} sid={sid} me={info.me} notes={info.notes} segmentId={phase3 ? current?.id : null} segments={segments} readOnly={readOnly} />
        </aside>
        <main className="room-main">
          {callPhase ? <>
            {state === 'error' ? <div className="alert danger"><span>Could not join the call: {error}</span><Button size="sm" className="right" onClick={() => location.reload()}>Retry</Button></div> : (
              <CallStage room={room} layout="interviewer" compact={coding || ws.open} />
            )}
            <CallControls room={room} state={state}>
              <span className="spacer" />
              {room && !readOnly && <WorkspaceButton ws={ws} setWs={setWs} />}
            </CallControls>
            {error && state !== 'error' && <div className="alert warn"><span>{error}</span></div>}
          </> : <Empty>{voice ? 'The AI screening has not started yet — the call opens when the candidate joins.' : <>This phase has no call. {s.type === 'oa' ? 'The integrity feed below updates live.' : ''}</>}</Empty>}
          {both && <Segmented value={tab} onChange={setTab} options={[['problem', 'Problem notepad'], ['workspace', 'Workspace']]} />}
          {showProblem && (
            <div className="work-split">
              <section className="card statement">
                {current.problem ? <><div className="caps mb-8">S{current.order} · problem</div><h2 className="mb-16">{current.problem.title}</h2><Md>{current.problem.statement}</Md></>
                  : <p className="muted">Coding station without a bank problem — pick one on the left to show it.</p>}
              </section>
              <Notepad room={room} sid={sid} token={token} segment={current} seed={seedFor === current.id} canEdit={!readOnly} canSave={!readOnly} apiRef={notepadApi} height="calc(100vh - 470px)" />
            </div>
          )}
          {showWs && <Workspace room={room} scratch={scratch} ws={ws} setWs={setWs} canEdit={!readOnly} height="calc(100vh - 500px)" />}
          {(phase3 || s.type === 'oa') && <Integrity api={api} sid={sid} enabled />}
          {s.type === 'screening' && <p className="small muted-2">{s.proctored ? 'Phase 2 is proctored: flagged moments go to the report for HR (no live alerts).' : 'Phase 2 is not proctored.'}</p>}
        </main>
      </div>
      {confirmEnd && (
        <Modal title="End the interview for everyone?" caps={title} onClose={() => setConfirmEnd(false)}
          footer={<><Button onClick={() => setConfirmEnd(false)}>Continue the call</Button><Button variant="danger" loading={busy} onClick={endCall}>End interview</Button></>}>
          {mustLeft.length > 0 && (
            <div className="alert warn mb-16"><div><b>{mustLeft.length} must-ask question{mustLeft.length > 1 ? 's are' : ' is'} not ticked:</b>
              <ul className="small">{mustLeft.map((q) => <li key={q.id}>{q.text}</li>)}</ul></div></div>
          )}
          <p className="muted">The call closes for the candidate and every interviewer; the recording and transcript go to evaluation.{phase3 && ' You will be asked for your scorecard next.'}</p>
          <p className="small muted-2 mt-8">Elapsed: <span className="mono">{dur(s.started_at, null)}</span></p>
        </Modal>
      )}
      {scorecard}
    </div>
  )
}
