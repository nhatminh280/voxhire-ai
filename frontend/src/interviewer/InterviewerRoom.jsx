// Interviewer room (SOW-06 §4, SOW-05 §4): call, stations + bank picker (Phase 3), question checklist
// (Phase 2 human), own notes per station, live integrity feed (Phase 3), End → scorecard.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { RoomEvent } from 'livekit-client'
import { client, errText } from '../lib/api.js'
import { fmtClock, kindLabel, LANG_LABEL, mmss } from '../lib/format.js'
import { flagTitle } from '../lib/integrity.js'
import { speechLang } from '../lib/media.js'
import { NOTIFY_KINDS } from '../lib/phase.js'
import { useTranscriptPoster } from '../lib/speech.js'
import { CallControls, CallStage, isCandidate, remotes, useData, useLiveKit } from '../components/CallStage.jsx'
import Notepad from '../components/Notepad.jsx'
import { useScratch, useWorkspaceState, Workspace, WorkspaceButton } from '../components/Workspace.jsx'
import { Button, Empty, Logo, Modal, Pill, Segmented, Spinner, useToast } from '../components/ui.jsx'
import { LangToggle, useT } from '../i18n/I18nProvider.jsx'
import { StatusPage } from '../candidate/CandidateEntry.jsx'

const Md = ({ children }) => <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{children || ''}</ReactMarkdown></div>
const COMPETENCIES = ['communication', 'problem_solving', 'technical_depth', 'collaboration']
const RECS = ['strong_no', 'no', 'yes', 'strong_yes']
const ENDED = ['evaluating', 'done', 'canceled', 'skipped']
// The interviewer pages sit outside the HR shell; where there is no topbar the VI/EN button floats in the corner.
const LangCorner = () => <div style={{ position: 'fixed', top: 12, right: 12, zIndex: 20 }}><LangToggle /></div>
const dur = (a, b) => mmss(((b ? new Date(b) : new Date()) - new Date(a)) / 1000)

function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(id) }, [ms])
  return now
}

function Stations({ segments, current, onReopen, disabled }) {
  const { t } = useT()
  useNow()
  if (!segments.length) return <p className="small muted">{t('interviewer.stations.none')}</p>
  return (
    <ol className="stations">
      {segments.map((g) => (
        <li key={g.id} className={g.id === current?.id ? 'on' : ''}>
          <span className={g.ended_at ? 'ok-text' : 'primary-text'} aria-hidden="true">{g.ended_at ? '✓' : '▶'}</span>
          <span className="label-mono-sm">S{g.order}</span>
          <span className="grow st-title">{g.kind === 'coding' ? (g.problem?.title || t('interviewer.stations.coding')) : t('interviewer.stations.qa')}</span>
          <span className="label-mono-sm muted">{dur(g.started_at, g.ended_at)}</span>
          {g.ended_at && onReopen && <button className="btn sm ghost" disabled={disabled} onClick={() => onReopen(g)} title={t('interviewer.stations.reopenTitle')}>{t('interviewer.stations.reopen')}</button>}
        </li>
      ))}
    </ol>
  )
}

function BankPicker({ api, sid, onShow, disabled }) {
  const { t } = useT()
  const [list, setList] = useState(null)
  const [note, setNote] = useState(null)
  const [f, setF] = useState({ topic: '', difficulty: '', language: '' })
  const [sel, setSel] = useState('')
  const [preview, setPreview] = useState(false)
  useEffect(() => {
    api.get(`/room/${sid}/bank`)
      .then(setList).catch((e) => { setList([]); setNote(e.status === 403 ? t('interviewer.bank.unavailable') : errText(e, t)) })
  }, [api, sid]) // eslint-disable-line react-hooks/exhaustive-deps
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
      <span className="caps">{t('interviewer.bank.title')}</span>
      {note && <p className="small warn-text">{note}</p>}
      <div className="filters">{filt('topic', t('interviewer.bank.topic'), uniq('topic'))}{filt('difficulty', t('interviewer.bank.level'), uniq('difficulty'))}{filt('language', t('interviewer.bank.lang'), uniq('language'))}</div>
      <select className="select" value={sel} onChange={(e) => setSel(e.target.value)} aria-label={t('interviewer.bank.problem')}>
        <option value="">{shown.length ? t('interviewer.bank.pick', { n: shown.length }) : t('interviewer.bank.noMatch')}</option>
        {shown.map((x) => <option key={x.ref} value={x.ref}>{x.title}{x.difficulty ? ` · ${x.difficulty}` : ''}</option>)}
      </select>
      <div className="row gap-8">
        <Button size="sm" variant="ghost" disabled={!p} onClick={() => setPreview(true)}>{t('interviewer.bank.preview')}</Button>
        <Button size="sm" variant="primary" className="grow" disabled={!p || disabled} onClick={() => onShow(p)}>{t('interviewer.bank.show')}</Button>
      </div>
      {preview && p && (
        <Modal wide title={p.title} caps={[p.topic, p.difficulty].filter(Boolean).join(' · ')} onClose={() => setPreview(false)}
          footer={<><Button onClick={() => setPreview(false)}>{t('interviewer.bank.close')}</Button><Button variant="primary" disabled={disabled} onClick={() => { setPreview(false); onShow(p) }}>{t('interviewer.bank.showToCandidate')}</Button></>}>
          <Md>{p.statement}</Md>
          {p.samples?.length > 0 && <div className="mt-16">{p.samples.map((s, i) => (
            <div key={i} className="sample"><div><span className="caps">{t('interviewer.bank.input')}</span><pre className="test-out">{s.stdin}</pre></div><div><span className="caps">{t('interviewer.bank.output')}</span><pre className="test-out">{s.stdout}</pre></div></div>
          ))}</div>}
        </Modal>
      )}
    </div>
  )
}

function Checklist({ questions, asked, onToggle, readOnly }) {
  const { t } = useT()
  if (!questions.length) return <p className="small muted">{t('interviewer.checklist.empty')}</p>
  return (
    <ul className="checklist">
      {questions.map((q, i) => (
        <li key={q.id} className={asked[q.id] ? 'done' : ''}>
          <label className="check top">
            <input type="checkbox" checked={!!asked[q.id]} disabled={readOnly} onChange={(e) => onToggle(q.id, e.target.checked)} />
            <span className="grow">
              <span className="label-mono-sm muted">Q{i + 1}</span> {q.text}
              {q.must_ask && <> <Pill tone="human">{t('interviewer.checklist.mustAsk')}</Pill></>}
              {q.expected && <details className="small muted mt-8"><summary>{t('interviewer.checklist.expected')}</summary><span className="pre">{q.expected}</span></details>}
            </span>
          </label>
        </li>
      ))}
    </ul>
  )
}

const AI_STATES = ['scheduled', 'precheck', 'in_qa', 'in_closing', 'disconnected', 'awaiting_hr', 'evaluating', 'completed', 'failed', 'canceled']
const HRQ_STATUSES = ['queued', 'asked', 'not_reached']

/** Phase 2 AI-led by voice, HR side (#16): the AI's state and progress, HR's own questions, notices. */
function VoicePanel({ api, sid, voice, questions, room, isHr }) {
  const { t, lang } = useT()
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
      toast(t('interviewer.voice.queued'))
    } catch (er) {
      const first = er.detail?.rejected?.[0]
      const code = first?.reason || first
      toast(t('interviewer.voice.notAdded', { why: errText(typeof code === 'string' ? { detail: code } : er, t) }), true)
    } finally { setBusy(false) }
  }
  const mine = live || Object.entries(voice?.hr_questions || {}).map(([id, text]) => ({ id, text, status: 'queued' }))
  return (
    <section className="col gap-8">
      <div className="row"><span className="caps">{t('interviewer.voice.title')}</span><span className="spacer" />
        <Pill tone={voice?.state === 'awaiting_hr' || voice?.state === 'failed' ? 'danger' : 'ai'} dot live={['in_qa', 'in_closing'].includes(voice?.state)}>{AI_STATES.includes(voice?.state) ? t(`interviewer.aiState.${voice.state}`) : voice?.state || t('interviewer.voice.notStarted')}</Pill></div>
      {cur && <div className="small muted">{cur.phase === 'closing' ? t('interviewer.voice.closing') : cur.index ? t('interviewer.voice.questionOf', { index: cur.index, total: cur.total }) : t('interviewer.voice.greeting')}{left != null && left > 0 && t('interviewer.voice.left', { time: mmss(left) })}{voice?.timer_warning === '2m_left' && t('interviewer.voice.twoMin')}</div>}
      <ul className="checklist">
        {questions.map((q, i) => (
          <li key={q.id} className={(cur?.phase === 'qa' && i < (cur.index || 0) - 1) || cur?.phase === 'closing' ? 'done' : ''}>
            <span className="label-mono-sm muted">Q{i + 1}</span> {q.text}{q.must_ask && <> <Pill tone="human">{t('interviewer.checklist.mustAsk')}</Pill></>}
          </li>
        ))}
      </ul>
      {isHr && <>
        <div className="caps mt-8">{t('interviewer.voice.yourQuestions', { n: mine.length })}</div>
        {mine.map((q) => <div key={q.id} className="small row gap-8"><Pill tone="dim">{HRQ_STATUSES.includes(q.status) ? t(`interviewer.hrq.${q.status}`) : q.status}</Pill><span className="grow">{q.text}</span></div>)}
        <form className="col gap-8" onSubmit={add}>
          <textarea className="textarea" rows={2} maxLength={500} placeholder={t('interviewer.voice.placeholder')} value={text} onChange={(e) => setText(e.target.value)} disabled={busy || !['in_qa', 'precheck', 'scheduled'].includes(voice?.state)} />
          <Button size="sm" variant="primary" loading={busy} disabled={text.trim().length < 3 || mine.length >= 5 || !['in_qa', 'precheck', 'scheduled'].includes(voice?.state)}>{t('interviewer.voice.add')}</Button>
        </form>
      </>}
      {voice?.notices?.length > 0 && <div className="col gap-4 mt-8">{voice.notices.slice(-4).map((n, i) => <div key={i} className="small muted">{n.ts ? fmtClock(new Date(n.ts * 1000).toISOString(), lang) : ''} · {NOTIFY_KINDS.includes(n.kind) ? t(`notify.${n.kind}`) : (n.message || n.kind)}</div>)}</div>}
    </section>
  )
}

function Integrity({ api, sid, enabled }) {
  const { t, lang } = useT()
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
  if (data && !data.proctored) return <p className="small muted">{t('interviewer.integrity.notProctored')}</p>
  const evs = (data?.events || []).slice().reverse()
  const counted = evs.filter((e) => e.counted && e.review_status !== 'dismissed').length
  return (
    <section className="card tight">
      <div className="row mb-8"><span className="caps">{t('interviewer.integrity.title')}</span>{alert && <Pill tone="danger">{t('interviewer.integrity.needsAttention')}</Pill>}<Pill tone={counted ? 'human' : 'ok'}>{t('interviewer.integrity.flagged', { n: counted })}</Pill><span className="spacer" /><span className="small muted-2">{t('interviewer.integrity.forReview')}</span></div>
      {alert && <div className="alert danger mb-8"><span>{alert.text}</span></div>}
      {!data ? <div className="skeleton" style={{ height: 24 }} /> : evs.length === 0 ? <p className="small muted">{t('interviewer.integrity.none')}</p> : (
        <ul className="feed">
          {evs.slice(0, 30).map((e) => (
            <li key={e.id} className={e.counted ? '' : 'dim'}>
              <span className="label-mono-sm muted">{fmtClock(e.started_at, lang)}</span>
              <Pill tone={e.severity === 'high' ? 'danger' : e.severity === 'medium' ? 'human' : 'dim'}>{kindLabel(e.kind, t)}</Pill>
              <span className="small muted grow">
                {e.details?.inventory ? t('interviewer.integrity.devices') : e.details?.detector ? t('interviewer.integrity.notChecked', { detector: e.details.detector }) : e.details?.key || e.details?.note || ''}
                {e.details?.length ? t('interviewer.integrity.chars', { n: e.details.length }) : ''}
              </span>
              <span className="label-mono-sm muted-2">{e.duration_s != null ? `${e.duration_s}s` : e.ended_at ? '' : t('interviewer.integrity.ongoing')}{e.frames ? t('interviewer.integrity.frames', { n: e.frames }) : ''}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function Notes({ api, sid, me, notes, segmentId, segments, readOnly }) {
  const { t } = useT()
  const mine = notes.find((n) => n.participant_id === me.id && (n.segment_id || null) === (segmentId || null))
  const [text, setText] = useState(mine?.text || '')
  const [state, setState] = useState(null)
  const pending = useRef(null)
  const flush = useCallback(() => { if (pending.current) { const p = pending.current; pending.current = null; clearTimeout(p.timer); p.run() } }, [])
  useEffect(() => { flush(); setText(mine?.text || ''); setState(null) }, [segmentId]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => flush, [flush])
  const change = (v) => {
    setText(v); setState({ saving: true })
    clearTimeout(pending.current?.timer)
    const seg = segmentId || null
    const run = () => api.put(`/room/${sid}/notes`, { segment_id: seg, text: v }).then(() => setState({ ok: true })).catch((e) => setState({ why: errText(e, t) }))
    pending.current = { run, timer: setTimeout(() => { pending.current = null; run() }, 1000) }
  }
  const segLabel = (id) => { const g = segments.find((x) => x.id === id); return g ? `S${g.order}` : t('interviewer.notes.call') }
  const others = notes.filter((n) => n.participant_id !== me.id && n.text?.trim())
  return (
    <div className="col gap-8">
      <div className="row"><span className="caps">{segmentId ? t('interviewer.notes.mineStation', { where: segLabel(segmentId) }) : t('interviewer.notes.mine')}</span><span className="spacer" /><span className="small muted-2" aria-live="polite">{state?.saving ? t('interviewer.notes.saving') : state?.ok ? t('interviewer.notes.saved') : state?.why ? t('interviewer.notes.notSaved', { why: state.why }) : ''}</span></div>
      {!readOnly && <textarea className="textarea" rows={6} value={text} onChange={(e) => change(e.target.value)} placeholder={t('interviewer.notes.placeholder')} />}
      {others.length > 0 && <>
        <span className="caps mt-8">{t('interviewer.notes.others')}</span>
        {others.map((n) => <div key={n.id} className="cradle small"><div className="label-mono-sm muted mb-8">{n.author} · {segLabel(n.segment_id)}</div><div className="pre">{n.text}</div></div>)}
      </>}
    </div>
  )
}

function Scorecard({ api, sid, initial, onClose, onSaved }) {
  const { t } = useT()
  const [ratings, setRatings] = useState(initial?.ratings || {})
  const [rec, setRec] = useState(initial?.recommendation || '')
  const [comment, setComment] = useState(initial?.comment || '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const complete = COMPETENCIES.every((k) => ratings[k]) && rec
  const save = async () => {
    setBusy(true); setErr(null)
    try { await api.put(`/room/${sid}/scorecard`, { ratings, recommendation: rec, comment }); onSaved() } catch (e) { setErr(errText(e, t)) } finally { setBusy(false) }
  }
  return (
    <Modal title={t('interviewer.scorecard.title')} caps={t('interviewer.scorecard.caps')} onClose={onClose}
      footer={<><Button onClick={onClose}>{t('interviewer.scorecard.later')}</Button><Button variant="primary" disabled={!complete} loading={busy} onClick={save}>{t('interviewer.scorecard.submit')}</Button></>}>
      <div className="col gap-16">
        {COMPETENCIES.map((k) => (
          <div key={k} className="rating-row">
            <span>{t(`interviewer.scorecard.comp.${k}`)}</span>
            <div className="rating" role="radiogroup" aria-label={t(`interviewer.scorecard.comp.${k}`)}>
              {[1, 2, 3, 4, 5].map((v) => (
                <button key={v} type="button" role="radio" aria-checked={ratings[k] === v} className={ratings[k] === v ? 'on' : ''} onClick={() => setRatings({ ...ratings, [k]: v })}>{v}</button>
              ))}
            </div>
          </div>
        ))}
        <div className="rating-row"><span>{t('interviewer.scorecard.recommendation')}</span><Segmented value={rec} options={RECS.map((k) => [k, t(`report.scorecard.${k}`)])} onChange={setRec} /></div>
        <label className="field"><span>{t('interviewer.scorecard.comment')}</span><textarea className="textarea" rows={4} value={comment} onChange={(e) => setComment(e.target.value)} placeholder={t('interviewer.scorecard.commentPlaceholder')} /></label>
        {err && <div className="alert danger"><span>{err}</span></div>}
      </div>
    </Modal>
  )
}

export default function InterviewerRoom({ sid, token, onInvalid }) {
  const { t } = useT()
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
      return <><LangCorner /><StatusPage tone="danger" icon="!" title={t('interviewer.room.noLongerTitle')} actions={<Button onClick={onInvalid}>{t('interviewer.room.joinAgain')}</Button>}>{err.detail === 'link_revoked' ? t('interviewer.room.revoked') : t('interviewer.room.expired')}</StatusPage></>
    }
    if (!info) return <><LangCorner /><StatusPage tone="danger" icon="!" title={t('interviewer.room.loadFailed')} actions={<Button onClick={load}>{t('common.tryAgain')}</Button>}>{errText(err, t)}</StatusPage></>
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
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false) }
  }
  const toggleAsked = (qid, on) => {
    setInfo((i) => { const a = { ...i.asked }; if (on) a[qid] = Date.now() / 1000; else delete a[qid]; return { ...i, asked: a } })
    api.put(`/room/${sid}/questions/${qid}/asked`, { asked: on }).catch((e) => toast(errText(e, t), true))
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
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false) }
  }

  const title = `${t(`phase.${s.type}`)} · ${info.candidate_name}`
  const scorecard = scoring && <Scorecard api={api} sid={sid} initial={info.my_scorecard} onClose={() => setScoring(false)} onSaved={() => { setScoring(false); setScored(true); load(); toast(t('interviewer.scorecard.saved')) }} />

  if (ended) {
    const canScore = phase3 && !hidden
    return (
      <>
        <LangCorner />
        <StatusPage title={t('interviewer.room.endedTitle')} actions={canScore && <Button variant="primary" onClick={() => setScoring(true)}>{info.my_scorecard || scored ? t('interviewer.scorecard.edit') : t('interviewer.scorecard.fill')}</Button>}>
          {canScore ? (info.my_scorecard || scored ? t('interviewer.room.thanksScored') : t('interviewer.room.thanksScore')) : t('interviewer.room.thanksHr')}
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
        {hidden && <Pill tone="dim">{t('interviewer.room.hiddenObserver')}</Pill>}
        <div className="spacer" />
        {running ? <span className="timer" title={t('interviewer.room.timerTitle')}>{dur(s.started_at, null)}</span> : <Pill tone="human">{t('interviewer.room.waiting')}</Pill>}
        <span className="label-mono-sm muted-2">{t('interviewer.room.planned', { n: s.duration_min })}</span>
        <LangToggle />
        {!readOnly && !voice && <Button variant="danger" disabled={!running} onClick={() => setConfirmEnd(true)}>{t('interviewer.room.endInterview')}</Button>}
      </header>
      <div className="room">
        <aside className="room-side">
          {phase3 && (
            <section className="col gap-8">
              <span className="caps">{t('interviewer.stations.title')}</span>
              <Stations segments={segments} current={current} disabled={!running || busy} onReopen={readOnly ? null : (g) => openStation({ reopen: g.id })} />
              {!readOnly && <>
                <Segmented value={current?.kind || 'qa'} disabled={!running || busy}
                  options={[['qa', t('interviewer.stations.qaOption')], ['coding', t('interviewer.stations.codingOption')]]} onChange={(k) => k !== (current?.kind || 'qa') && openStation({ kind: k })} />
                <BankPicker api={api} sid={sid} disabled={!running || busy} onShow={(p) => openStation({ kind: 'coding', problem_ref: p.ref })} />
                {!running && <p className="small muted-2">{t('interviewer.stations.startsWhen')}</p>}
              </>}
            </section>
          )}
          {voice && <VoicePanel api={api} sid={sid} voice={info.voice || voice} questions={info.questions || []} room={room} isHr={!!info.voice} />}
          {s.type === 'screening' && !voice && (
            <section className="col gap-8">
              <div className="row"><span className="caps">{t('interviewer.checklist.title')}</span><span className="spacer" /><span className="label-mono-sm muted">{t('interviewer.checklist.asked', { n: Object.keys(info.asked).length, total: info.questions.length })}</span></div>
              <Checklist questions={info.questions} asked={info.asked} onToggle={toggleAsked} readOnly={readOnly} />
            </section>
          )}
          <div className="divider" style={{ margin: 0 }} />
          <Notes api={api} sid={sid} me={info.me} notes={info.notes} segmentId={phase3 ? current?.id : null} segments={segments} readOnly={readOnly} />
        </aside>
        <main className="room-main">
          {callPhase ? <>
            {state === 'error' ? <div className="alert danger"><span>{t('interviewer.room.callError', { error })}</span><Button size="sm" className="right" onClick={() => location.reload()}>{t('common.retry')}</Button></div> : (
              <CallStage room={room} layout="interviewer" compact={coding || ws.open} />
            )}
            <CallControls room={room} state={state}>
              <span className="spacer" />
              {room && !readOnly && <WorkspaceButton ws={ws} setWs={setWs} />}
            </CallControls>
            {error && state !== 'error' && <div className="alert warn"><span>{error}</span></div>}
          </> : <Empty>{voice ? t('interviewer.room.aiNotStarted') : <>{t('interviewer.room.noCall')} {s.type === 'oa' ? t('interviewer.room.oaFeed') : ''}</>}</Empty>}
          {both && <Segmented value={tab} onChange={setTab} options={[['problem', t('interviewer.room.problemTab')], ['workspace', t('interviewer.room.workspaceTab')]]} />}
          {showProblem && (
            <div className="work-split">
              <section className="card statement">
                {current.problem ? <><div className="caps mb-8">{t('interviewer.room.problemCaps', { n: current.order })}</div><h2 className="mb-16">{current.problem.title}</h2><Md>{current.problem.statement}</Md></>
                  : <p className="muted">{t('interviewer.room.noBankProblem')}</p>}
              </section>
              <Notepad room={room} sid={sid} token={token} segment={current} seed={seedFor === current.id} canEdit={!readOnly} canSave={!readOnly} apiRef={notepadApi} height="calc(100vh - 470px)" />
            </div>
          )}
          {showWs && <Workspace room={room} scratch={scratch} ws={ws} setWs={setWs} canEdit={!readOnly} height="calc(100vh - 500px)" />}
          {(phase3 || s.type === 'oa') && <Integrity api={api} sid={sid} enabled />}
          {s.type === 'screening' && <p className="small muted-2">{s.proctored ? t('interviewer.integrity.proctoredNote') : t('interviewer.integrity.notProctored')}</p>}
        </main>
      </div>
      {confirmEnd && (
        <Modal title={t('interviewer.room.endTitle')} caps={title} onClose={() => setConfirmEnd(false)}
          footer={<><Button onClick={() => setConfirmEnd(false)}>{t('interviewer.room.continue')}</Button><Button variant="danger" loading={busy} onClick={endCall}>{t('interviewer.room.endInterview')}</Button></>}>
          {mustLeft.length > 0 && (
            <div className="alert warn mb-16"><div><b>{t('interviewer.room.mustLeft', { n: mustLeft.length })}</b>
              <ul className="small">{mustLeft.map((q) => <li key={q.id}>{q.text}</li>)}</ul></div></div>
          )}
          <p className="muted">{t('interviewer.room.endBody')}{phase3 && t('interviewer.room.scorecardNext')}</p>
          <p className="small muted-2 mt-8">{t('interviewer.room.elapsed')} <span className="mono">{dur(s.started_at, null)}</span></p>
        </Modal>
      )}
      {scorecard}
    </div>
  )
}
