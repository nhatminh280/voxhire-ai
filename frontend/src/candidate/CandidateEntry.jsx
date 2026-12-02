// Candidate phase link: /interview/:sid?t=<jwt> → lobby (window, devices, consent) → the phase.
import '../rooms.css'
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { client, errText, scopedToken } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { PHASE_TITLE } from '../lib/phase.js'
import { getCamMic, isPhone, mediaErrorText, useMicLevel } from '../lib/media.js'
import { screenCheckable } from '../lib/integrity.js'
import { Button, Card, Logo, Pill, Spinner } from '../components/ui.jsx'

const OATest = lazy(() => import('./OATest.jsx'))
const ScreeningAI = lazy(() => import('./ScreeningAI.jsx'))
const ScreeningVoice = lazy(() => import('./ScreeningVoice.jsx'))
const CallRoom = lazy(() => import('./CallRoom.jsx'))

export function useCandidateToken(sid) {
  const [params] = useSearchParams()
  const store = scopedToken('cand', sid)
  const t = params.get('t')
  if (t && store.get() !== t) store.set(t)
  return t || store.get()
}

export function StatusPage({ tone = 'ok', icon = '✓', title, children, actions }) {
  return (
    <div className="full-center">
      <div className="status-card card raised">
        <div className={`status-icon ${tone}`} aria-hidden="true">{icon}</div>
        <h1>{title}</h1>
        <div className="muted status-body">{children}</div>
        {actions && <div className="row gap-8 mt-24" style={{ justifyContent: 'center' }}>{actions}</div>}
        <div className="mt-24 center"><Logo /></div>
      </div>
    </div>
  )
}

export function CandidateBar({ title, children }) {
  return (
    <header className="topbar">
      <Logo />
      <span className="muted-2">/</span>
      <span className="label-mono muted">{title}</span>
      <div className="spacer" />
      {children}
    </header>
  )
}

function Countdown({ to, onDone }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id) }, [])
  const left = Math.max(0, new Date(to).getTime() - now)
  useEffect(() => { if (left === 0) onDone?.() }, [left === 0]) // eslint-disable-line react-hooks/exhaustive-deps
  const d = Math.floor(left / 86400e3), h = Math.floor(left / 3600e3) % 24, m = Math.floor(left / 60e3) % 60, s = Math.floor(left / 1e3) % 60
  const pad = (x) => String(x).padStart(2, '0')
  return <span className="countdown" role="timer">{d > 0 && `${d}d `}{pad(h)}:{pad(m)}:{pad(s)}</span>
}

function DeviceCheck({ stream, setStream, needCamera }) {
  const vref = useRef(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const level = useMicLevel(stream)
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream])
  const turnOn = async () => {
    setBusy(true); setErr(null)
    try { setStream(await getCamMic()) } catch (e) { setErr(mediaErrorText(e)) } finally { setBusy(false) }
  }
  const cam = stream?.getVideoTracks()[0]
  return (
    <Card caps="Step 1" title="Camera and microphone">
      <div className="preview">
        {stream ? <video ref={vref} autoPlay muted playsInline className="mirror" /> : (
          <div className="preview-empty">
            <span className="muted small">{needCamera ? 'Your camera and microphone are needed for this phase.' : 'Your microphone and camera are needed.'}</span>
            <Button variant="primary" onClick={turnOn} loading={busy}>Turn on camera &amp; mic</Button>
          </div>
        )}
        {stream && <span className="preview-tag"><i className="dot live" />{cam?.label?.slice(0, 40) || 'Camera'}</span>}
      </div>
      {err && <div className="alert danger mt-16"><span>{err}</span><Button size="sm" className="right" onClick={turnOn}>Retry</Button></div>}
      {stream && (
        <div className="row mt-16 wrap">
          <span className="caps">Mic level</span>
          <span className="meter wide" aria-label="Microphone level"><i style={{ width: `${Math.round(level * 100)}%` }} /></span>
          <span className={`small ${level > 0.08 ? 'ok-text' : 'muted'}`}>{level > 0.08 ? 'We can hear you' : 'Say something to test'}</span>
        </div>
      )}
    </Card>
  )
}

function ConsentText({ info }) {
  const proctored = info.proctoring !== 'off'
  return (
    <div className="consent-text small">
      <p><b>What is recorded.</b> Your camera and microphone are recorded during this phase{info.type === 'oa' ? '' : ', together with a speech-to-text transcript'}.
        The recording, transcript and any images are kept for <b>{info.retention_days} days</b>, then deleted.</p>
      {proctored && <>
        <p><b>What is checked.</b> While you work, the page notes moments when you look away from the screen, another person appears on camera,
          a phone is visible, you leave the page or switch windows, or a device (camera, microphone, speaker, second screen) is plugged in or removed.
          USB devices cannot be checked by a web browser.</p>
        <p>Nothing is decided automatically: <b>a person reviews every flagged moment</b>, and nothing interrupts you during the session.</p>
      </>}
      <p><b>Who processes the data.</b> Speech-to-text and the AI evaluation run through external providers; the video stays on our servers.</p>
    </div>
  )
}

function Lobby({ sid, token, info, reload, onStart, stream, setStream }) {
  const [agree, setAgree] = useState(info.consented)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const phone = isPhone()
  const w = info.window
  const resume = info.status === 'in_progress'
  const open = w.open || resume
  const title = PHASE_TITLE[info.type]
  const proctored = info.proctoring !== 'off'
  // a proctored phase needs the second-screen check (Chrome / Edge on a computer): checked by feature, not by name
  const noScreenCheck = proctored && !phone && !screenCheckable()
  const rules = {
    oa: [`${info.duration_min} minutes, one sitting — the timer starts when you press Start and keeps running if you close the page.`,
      'Answer the quiz questions and solve the coding tasks in any order; your work saves automatically.',
      'Stay on this page with your face visible. Use only the built-in editor.'],
    screening: info.mode === 'ai_led' && info.voice
      ? ['An AI interviewer talks with you in a voice call; answer by speaking, as with a person.', 'It waits until you finish and may ask a short follow-up.',
        `Find a quiet room. Planned length: about ${info.duration_min} minutes.`]
      : info.mode === 'ai_led'
      ? ['An AI assistant reads each question aloud; answer by speaking.', 'Press Done (or the space bar) when you finish an answer. You can ask it to repeat a question.',
        'Find a quiet room. Use Chrome or Edge for the best speech recognition.']
      : ['A video call with the interviewer.', 'Find a quiet room with good light.', `Planned length: ${info.duration_min} minutes.`],
    interview: ['A video call with one or more interviewers.', 'Some parts use a shared code notepad — no code is run.', 'Stay on this page with your face visible.'],
  }[info.type]

  const start = async () => {
    setBusy(true); setErr(null)
    try {
      if (!info.consented) await client(token).post(`/c/${sid}/consent`, { accepted: true, proctoring: info.proctoring }) // what this screen said
      onStart()
    } catch (e) { setErr(errText(e)) } finally { setBusy(false) }
  }

  return (
    <div className="app">
      <CandidateBar title={`${title} · ${info.candidate_name}`}>
        <Pill tone={info.type === 'interview' || info.mode === 'human_led' ? 'human' : 'ai'}>{info.company}</Pill>
      </CandidateBar>
      <main className="page lobby-page">
        <div className="page-head">
          <div>
            <div className="caps">{info.position}</div>
            <h1>{title}</h1>
          </div>
        </div>
        {phone && <div className="alert warn mb-16"><span>This phase needs a desktop or laptop computer with a camera (Chrome or Edge). Please open this link on a computer.</span></div>}
        {noScreenCheck && <div className="alert warn mb-16"><span>This browser cannot run the checks of this phase. Please open this link in Chrome or Edge on a computer.</span></div>}
        <div className="lobby">
          <div className="col gap-16">
            <DeviceCheck stream={stream} setStream={setStream} needCamera />
            <Card caps="Step 2" title="Consent">
              <ConsentText info={info} />
              <label className="check mt-16">
                <input type="checkbox" checked={agree} disabled={info.consented} onChange={(e) => setAgree(e.target.checked)} />
                <span>I understand and agree to the recording{proctored ? ' and the checks' : ''} described above.</span>
              </label>
            </Card>
          </div>
          <div className="col gap-16">
            <Card caps="When">
              <div className="kv">
                <span>Scheduled</span><span className="mono">{fmtTime(w.scheduled_at)}</span>
                <span>Duration</span><span className="mono">{info.duration_min} min</span>
                <span>Opens</span><span className="mono">{fmtTime(w.opens_at)}</span>
              </div>
              {!open && !w.closed && w.opens_at && (
                <div className="cradle mt-16 center col gap-4">
                  <span className="caps">Opens in</span>
                  <Countdown to={w.opens_at} onDone={reload} />
                  <span className="small muted">You can join 15 minutes before the start time.</span>
                </div>
              )}
              {w.closed && !resume && <div className="alert danger mt-16"><span>The time window for this phase has closed. Please contact HR.</span></div>}
              {info.can_reschedule && (
                <Link className="small mt-16" style={{ display: 'inline-block' }} to={`/interview/${sid}/reschedule?t=${encodeURIComponent(token)}`}>Can't make this time?</Link>
              )}
            </Card>
            <Card caps="Before you start">
              <ul className="rules">{(proctored ? [...rules, 'Sit alone and unplug any second screen before you start.'] : rules).map((r) => <li key={r}>{r}</li>)}</ul>
              {proctored && <p className="small muted mt-8">For the first few seconds, look straight at the screen so the camera can calibrate.</p>}
            </Card>
            {err && <div className="alert danger"><span>{err}</span></div>}
            <Button variant="primary" size="lg" onClick={start} loading={busy}
              disabled={phone || noScreenCheck || !open || !stream || !agree || (w.closed && !resume)}>
              {resume ? 'Resume' : 'Start'} {title.toLowerCase()} →
            </Button>
            {!stream && <span className="small muted-2 center">Turn on your camera and microphone to continue.</span>}
          </div>
        </div>
      </main>
    </div>
  )
}

export default function CandidateEntry() {
  const { sid } = useParams()
  const token = useCandidateToken(sid)
  const [info, setInfo] = useState(null)
  const [err, setErr] = useState(null)
  const [stage, setStage] = useState('lobby') // lobby | run | thanks
  const [stream, setStream] = useState(null)

  const load = useCallback(async () => {
    try { setInfo(await client(token).get(`/c/${sid}`)); setErr(null) } catch (e) { setErr(e) }
  }, [sid, token])
  useEffect(() => { if (token) load() }, [load, token])
  useEffect(() => () => stream?.getTracks().forEach((t) => t.stop()), [stream])
  // Re-check the window every 30 s while waiting in the lobby.
  useEffect(() => {
    if (stage !== 'lobby' || !info || info.window.open) return
    const id = setInterval(load, 30_000)
    return () => clearInterval(id)
  }, [stage, info, load])

  const done = useCallback(() => { setStage('thanks'); stream?.getTracks().forEach((t) => t.stop()) }, [stream])

  if (!token) return <StatusPage tone="danger" icon="!" title="This link is incomplete">Open the link exactly as it appears in your email.</StatusPage>
  if (err) {
    if (err.status === 410) return <StatusPage tone="warn" icon="↻" title="This link was replaced">Your interview time was changed, so this link no longer works. Check your latest email for the new link.</StatusPage>
    if (err.status === 401 || err.status === 403) return <StatusPage tone="danger" icon="!" title="This link is not valid">It may be incomplete or for another step. Open the latest link from your email.</StatusPage>
    if (err.status === 404) return <StatusPage tone="danger" icon="?" title="Not found">This phase does not exist any more.</StatusPage>
    return <StatusPage tone="danger" icon="!" title="Something went wrong" actions={<Button onClick={load}>Try again</Button>}>{errText(err)}</StatusPage>
  }
  if (!info) return <div className="full-center"><Spinner /></div>
  if (stage === 'thanks' || ['evaluating', 'done'].includes(info.status)) {
    return <StatusPage title="Thank you!">You have finished this step. HR will contact you about the next steps by email. You can close this page.</StatusPage>
  }
  if (info.case_completed) return <StatusPage tone="dim" icon="■" title="This process is closed">HR has completed this hiring process. Thank you for your time.</StatusPage>
  if (info.status === 'canceled') return <StatusPage tone="warn" icon="✕" title="This phase was canceled">HR canceled this step. They will contact you if anything changes.</StatusPage>
  if (info.status === 'skipped') return <StatusPage tone="dim" icon="→" title="Nothing to do here">This step is not part of your process.</StatusPage>
  if (info.state === 'expired') return <StatusPage tone="warn" icon="⏱" title="The time window has closed">This phase was not started in time. Please contact HR to arrange a new time.</StatusPage>

  if (stage === 'lobby') return <Lobby sid={sid} token={token} info={info} reload={load} onStart={() => { setInfo({ ...info, consented: true }); setStage('run') }} stream={stream} setStream={setStream} />

  const props = { sid, token, info, stream, onDone: done }
  return (
    <Suspense fallback={<div className="full-center"><Spinner /></div>}>
      {info.type === 'oa' ? <OATest {...props} /> : info.type === 'screening' && info.mode === 'ai_led' ? (info.voice ? <ScreeningVoice {...props} /> : <ScreeningAI {...props} />) : <CallRoom {...props} />}
    </Suspense>
  )
}
