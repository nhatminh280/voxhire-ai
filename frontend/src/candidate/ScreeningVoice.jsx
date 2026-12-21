// Phase 2 AI mode by voice (#16): the candidate joins the LiveKit room, the AI interviewer (a LiveKit worker driven by the
// Orchestrator) talks. Mic check first (the AI stays silent until the backend reports it), then the conversation.
// Recorded; proctored like OA / Phase 3 when the backend says so (info.proctoring, #29): the detectors read the camera
// only, the mic track sent to LiveKit is untouched. The page only knows the phase status, the AI state and the progress
// (contract 4.2).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { RoomEvent, Track } from 'livekit-client'
import { client, errText } from '../lib/api.js'
import { mmss } from '../lib/format.js'
import { useMicLevel } from '../lib/media.js'
import { proctoringOn } from '../lib/phase.js'
import { useProctoring } from '../lib/proctor.js'
import { useRecorder } from '../lib/recorder.js'
import { farewellDone, statusKey } from '../lib/voiceEnd.js'
import { AgentFace } from '../avatar/AiFace.jsx'
import { CallControls, useLiveKit } from '../components/CallStage.jsx'
import { Button, Pill, Spinner } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { CandidateBar, StatusPage } from './CandidateEntry.jsx'

const MIC_OK_MS = 1200 // this much speech above the threshold passes the mic check
const LEVEL_ON = 0.08
const isAgent = (p) => p?.identity?.startsWith('agent-')

/** Plays every remote audio track (the AI's voice) — the page has no tiles. */
function RemoteAudio({ room }) {
  const [tracks, setTracks] = useState([])
  useEffect(() => {
    if (!room) return undefined
    const sync = () => setTracks([...room.remoteParticipants.values()].flatMap((p) =>
      [...p.audioTrackPublications.values()].filter((t) => t.track && t.source === Track.Source.Microphone).map((t) => t.track)))
    sync()
    const evs = [RoomEvent.TrackSubscribed, RoomEvent.TrackUnsubscribed, RoomEvent.ParticipantDisconnected]
    evs.forEach((e) => room.on(e, sync))
    return () => evs.forEach((e) => room.off(e, sync))
  }, [room])
  return tracks.map((t) => <AudioEl key={t.sid} track={t} />)
}

function AudioEl({ track }) {
  const ref = useRef(null)
  useEffect(() => {
    const el = ref.current
    track.attach(el)
    return () => track.detach(el)
  }, [track])
  return <audio ref={ref} autoPlay />
}

/** The AI participant's state (livekit-agents `lk.agent.state`) and its latest spoken line (the `lk.transcription` stream). */
function useAgent(room) {
  const [state, setState] = useState(null)
  const [present, setPresent] = useState(false)
  const [caption, setCaption] = useState('')
  useEffect(() => {
    if (!room) return undefined
    const read = () => {
      const a = [...room.remoteParticipants.values()].find(isAgent)
      setPresent(!!a)
      setState(a ? (a.attributes?.['lk.agent.state'] || (a.isSpeaking ? 'speaking' : 'listening')) : null)
    }
    read()
    const evs = [RoomEvent.ParticipantAttributesChanged, RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected, RoomEvent.ActiveSpeakersChanged]
    evs.forEach((e) => room.on(e, read))
    let registered = false
    try {
      room.registerTextStreamHandler('lk.transcription', async (reader, info) => {
        if (!info?.identity?.startsWith('agent-')) return // the AI's words only, never the candidate's own transcript
        let text = ''
        for await (const chunk of reader) { text += chunk; setCaption(text) }
      })
      registered = true
    } catch { /* another handler owns the topic */ }
    return () => {
      evs.forEach((e) => room.off(e, read))
      if (registered) { try { room.unregisterTextStreamHandler('lk.transcription') } catch { /* gone */ } }
    }
  }, [room])
  return { state, present, caption }
}

function progressLabel(progress, ui) {
  const cur = (progress?.parts || []).find((p) => p.status === 'current')
  if (!cur) return null
  if (cur.phase === 'closing') return ui.closing
  return cur.total && cur.index ? ui.question(cur.index, cur.total) : null // index = main questions asked so far (1-based)
}

export default function ScreeningVoice({ sid, token, info, stream, onDone }) {
  const api = useMemo(() => client(token), [token])
  const { t, tFor } = useT()
  // What the candidate hears and sees of the interview itself stays in the case language, whatever the UI language is.
  const cl = info.language
  const ui = {
    checkTitle: tFor(cl, 'screening.voice.checkTitle'), checkHint: tFor(cl, 'screening.voice.checkHint'), heard: tFor(cl, 'screening.voice.heard'),
    say: tFor(cl, 'screening.voice.say'), start: tFor(cl, 'screening.voice.start'), waitingAi: tFor(cl, 'screening.voice.waitingAi'),
    speaking: tFor(cl, 'screening.voice.speaking'), listening: tFor(cl, 'screening.voice.listening'), thinking: tFor(cl, 'screening.voice.thinking'),
    ending: tFor(cl, 'screening.voice.ending'), joining: tFor(cl, 'screening.voice.joining'), paused: tFor(cl, 'screening.voice.paused'),
    pausedBody: tFor(cl, 'screening.voice.pausedBody'), left: tFor(cl, 'screening.voice.left'), audio: tFor(cl, 'screening.voice.audio'),
    closing: tFor(cl, 'screening.closing'), question: (i, n) => tFor(cl, 'screening.question', { i, n }),
    tips: [tFor(cl, 'screening.voice.tip1'), tFor(cl, 'screening.voice.tip2'), tFor(cl, 'screening.voice.tip3')],
  }
  const { room, state: conn, error } = useLiveKit({ sid, token, publish: true, stream })
  const agent = useAgent(room)
  const level = useMicLevel(stream)
  const [status, setStatus] = useState(null) // {status, state, progress, timer_warning}
  const [stage, setStage] = useState('check') // check | waiting | live
  const [heardMs, setHeardMs] = useState(0)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const [now, setNow] = useState(Date.now())
  const [canPlay, setCanPlay] = useState(true)
  const [endedAt, setEndedAt] = useState(null) // when this page first saw the session end
  const [spoken, setSpoken] = useState(false) // the AI was seen speaking after the end (its goodbye has started)
  const [quietSince, setQuietSince] = useState(null) // since when the AI has not been speaking, once it has spoken
  const ended = status && status.status !== 'in_progress'
  const recState = useRecorder({ sid, token, stream, enabled: !!room && !ended })
  const vref = useRef(null) // the detectors' hidden camera view (this page shows no tiles)
  const proctored = proctoringOn(info)
  const paused = status?.state === 'awaiting_hr' // the page shows a status page then: the probe video remounts after it
  useProctoring({ sid, token, enabled: !!room && !ended && !paused && proctored,
                  aiVision: info.ai_vision, videoEl: vref, profile: info.proctoring })
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream, room, paused])

  // Phase status + AI state, polled (the backend gets them from the Orchestrator's webhooks).
  const poll = useCallback(() => api.get(`/c/${sid}/screening/voice`).then((s) => {
    setStatus(s)
    if (s.state && !['scheduled', 'precheck'].includes(s.state)) setStage('live')
  }).catch(() => {}), [api, sid])
  useEffect(() => {
    if (!room) return undefined
    poll()
    const id = setInterval(poll, 3000)
    return () => clearInterval(id)
  }, [room, poll])
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id) }, [])
  // The session ends in the same step the AI is told to say goodbye: keep the live screen (and the AI's voice) until it is done.
  useEffect(() => { if (ended && endedAt == null) setEndedAt(Date.now()) }, [ended, endedAt])
  useEffect(() => {
    if (!ended || endedAt == null) return
    if (agent.state === 'speaking') { setSpoken(true); setQuietSince(null); return }
    if (spoken) { const t = Date.now(); setQuietSince((q) => q ?? t) }
  }, [ended, endedAt, agent.state, spoken])
  const farewellOver = !!ended && endedAt != null && farewellDone({ endedAt, now, agentPresent: agent.present, agentState: agent.state, quietSince, spoken })
  const [done, setDone] = useState(false) // latched: once the thank-you page is due it stays, even if the AI says one more line
  if (farewellOver && !done) setDone(true)
  useEffect(() => { if (done) { const t = setTimeout(onDone, 5000); return () => clearTimeout(t) } return undefined }, [done, onDone])
  useEffect(() => {
    if (!room) return undefined
    const f = () => setCanPlay(room.canPlaybackAudio)
    f()
    room.on(RoomEvent.AudioPlaybackStatusChanged, f)
    return () => room.off(RoomEvent.AudioPlaybackStatusChanged, f)
  }, [room])

  // Mic check: count the time the level stays above the threshold.
  const last = useRef(Date.now())
  useEffect(() => {
    const t = Date.now()
    const dt = Math.min(200, t - last.current)
    last.current = t
    if (stage === 'check' && level > LEVEL_ON) setHeardMs((x) => x + dt)
  }, [level, stage])

  // After "Start": report the check until the AI has seen the candidate (409 ai_not_ready → retry).
  const report = useCallback(async () => {
    setBusy(true); setErr(null)
    try {
      for (;;) {
        try {
          const s = await api.post(`/c/${sid}/screening/voice/precheck`, { passed: true })
          setStatus(s)
          setStage('live')
          return
        } catch (e) {
          if (e.status === 409 && e.detail === 'ai_not_ready') { setStage('waiting'); await new Promise((r) => setTimeout(r, 2000)); continue }
          throw e
        }
      }
    } catch (e) { setErr(errText(e, t)); setStage('check') } finally { setBusy(false) }
  }, [api, sid, t])

  if (conn === 'error') return <StatusPage tone="danger" icon="!" title={t('screening.voice.joinFailed')} actions={<Button onClick={() => location.reload()}>{t('common.tryAgain')}</Button>}>{error}</StatusPage>
  if (done) return <StatusPage title={t('candidate.thanks.title')}>{t('screening.voice.ended')}</StatusPage>
  if (!ended && status?.state === 'awaiting_hr') return <StatusPage tone="warn" icon="‖" title={ui.paused}>{ui.pausedBody}</StatusPage>

  const label = progressLabel(status?.progress, ui)
  const deadline = status?.progress?.deadline ? status.progress.deadline * 1000 - now : null
  const aiState = !agent.present ? 'joining' : agent.state
  const stateText = { speaking: ui.speaking, listening: ui.listening, thinking: ui.thinking, joining: ui.joining, ending: ui.ending }[statusKey({ aiState, ended })] || ' '

  return (
    <div className="app">
      <CandidateBar title={`${t('phase.screening')} · ${info.candidate_name}`}>
        {recState === 'recording' && <span className="rec"><i className="dot" />REC</span>}
        {proctored && <Pill tone="dim" title={t('candidate.proctoringOn')}>{t('candidate.proctored')}</Pill>}
        {label && <Pill tone="ai">{label}</Pill>}
        {deadline != null && deadline > 0 && <span className={`timer ${status?.timer_warning ? 'warn-text' : ''}`} title={t('screening.voice.timeLeft')}>{mmss(deadline / 1000)} {ui.left}</span>}
      </CandidateBar>
      <main className="page page-narrow screening">
        {!room ? <div className="center col gap-16 mt-24"><Spinner /><span className="muted">{t(`candidate.call.state.${conn}`)}…</span></div> : stage !== 'live' ? (
          <div className="card raised center col gap-16 screening-start">
            <h2>{ui.checkTitle}</h2>
            <p className="muted" style={{ maxWidth: 520, textAlign: 'center' }}>{ui.checkHint}</p>
            <div className="row center gap-8"><span className="caps">{t('screening.mic')}</span><span className="meter wide"><i style={{ width: `${Math.round(level * 100)}%` }} /></span></div>
            <span className={`small ${heardMs >= MIC_OK_MS ? 'ok-text' : 'muted'}`}>{heardMs >= MIC_OK_MS ? ui.heard : ui.say}</span>
            {stage === 'waiting' && <div className="row gap-8"><Spinner /><span className="muted">{ui.waitingAi}</span></div>}
            {err && <div className="alert danger"><span>{err}</span></div>}
            <ul className="rules small" style={{ textAlign: 'left' }}>{ui.tips.map((tip) => <li key={tip}>{tip}</li>)}</ul>
            <Button variant="primary" size="lg" onClick={report} loading={busy} disabled={heardMs < MIC_OK_MS || busy}>{ui.start}</Button>
          </div>
        ) : (
          <div className="col gap-24">
            <div className="center col gap-16">
              <AgentFace room={room} state={aiState} listen={level} fallback={(
                <div className={`speaking-orb ${aiState === 'speaking' ? 'on' : ''} ${aiState === 'listening' ? 'listen' : ''}`} style={aiState === 'listening' ? { '--lvl': level } : undefined}>
                  <span className="orb-core" />
                </div>
              )} />
              <span className="caps">{stateText}</span>
              {agent.caption && <p className="assistant-line" aria-live="polite">{agent.caption}</p>}
            </div>
            <div className="row center"><CallControls room={room} state={conn} /></div>
          </div>
        )}
        {!canPlay && room && <Button onClick={() => room.startAudio()}>{ui.audio}</Button>}
        <RemoteAudio room={room} />
        <video ref={vref} autoPlay muted playsInline className="probe-video" aria-hidden="true" />
      </main>
    </div>
  )
}
