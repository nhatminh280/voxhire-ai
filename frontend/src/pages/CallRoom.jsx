import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon, Spinner } from '@/components/icons.jsx'
import Markdown from '@/components/Markdown.jsx'
import TicketButton from '@/components/TicketButton.jsx'
import CallControls from '@/components/call/CallControls.jsx'
import DeviceCheck from '@/components/call/DeviceCheck.jsx'
import NotepadEditor from '@/components/call/NotepadEditor.jsx'
import VideoTile from '@/components/call/VideoTile.jsx'
import '@/components/call/call.css'
import { fetchCallToken, fetchNotepad } from '@/api/live.js'
import { useCallRoom } from '@/hooks/useCallRoom.js'
import { useCameraRecorder } from '@/hooks/useCameraRecorder.js'
import { useMediaPreview } from '@/hooks/useMediaPreview.js'
import { useMicRecorder } from '@/hooks/useMicRecorder.js'
import { useProctoring } from '@/hooks/useProctoring.js'
import { problemOf, roomCommand } from '@/utils/callRoom.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'
import {
  HEARTBEAT_MS,
  acquireSession,
  releaseSession,
  renewSession,
} from '@/utils/candidateSession.js'
import {
  fetchCandidateView,
  markRecordingStarted,
  uploadChunk,
  uploadRecording,
} from '@/utils/interviews.js'
import { NotepadSync } from '@/utils/notepadSync.js'
import { ticketDiagnostics } from '@/utils/tickets.js'

const PROCTORING_DELAY_MS = 15_000
const RESYNC_MS = 30_000

// The candidate's side of a human-led session (SOW-13 B7 human mode, B9):
// a lobby with a camera / mic check, then a two-way call with the
// interviewer(s). The interviewer switches the screen between talking (QA)
// and coding — a problem statement plus the shared notepad, synced live.
// The camera is recorded (with the call's audio mixed in) and proctored as
// in the AI room; the microphone is also recorded on its own for the
// transcript HR gets after the call. One tab at a time (the session lease).
export default function CallRoom({ sessionId }) {
  // loading | lobby | joining | live | saving | ended | not_yet | expired | locked | superseded | error
  const [phase, setPhase] = useState('loading')
  const [view, setView] = useState(null)
  const [errMsg, setErrMsg] = useState('')
  const [opensAt, setOpensAt] = useState(null)
  const [connection, setConnection] = useState(null)
  const [mode, setMode] = useState('qa')
  const [problem, setProblem] = useState(null)
  const [proctoringActive, setProctoringActive] = useState(false)
  const [sync] = useState(() => new NotepadSync())
  const preview = useMediaPreview()

  // ── the camera recording (as the AI room records it) ────────────────────
  const onChunk = useCallback(async (blob, part) => {
    try {
      await uploadChunk(sessionId, blob, part)
    } catch (e) {
      console.warn('[recording] periodic chunk upload failed:', e)
    }
  }, [sessionId])
  const recorder = useCameraRecorder({ onChunk })
  const recorderRef = useRef(null)
  const finalizedRef = useRef(false)
  useEffect(() => {
    recorderRef.current = recorder
  }, [recorder])

  // Stop the camera recorder and upload it, once, whichever end comes first
  // (a recorder that never started has nothing to upload).
  const finalizeRecording = useCallback(async () => {
    const rec = recorderRef.current
    if (finalizedRef.current || !rec?.recording) return
    finalizedRef.current = true
    try {
      const blob = await rec.stop()
      // this recorder run's part (SOW-13 P6): a rejoin is a new part
      if (blob) await uploadRecording(sessionId, blob, rec.getPart?.())
    } catch (e) {
      console.error('[recording] finalize/upload failed:', e)
    }
  }, [sessionId])

  // ── the call ─────────────────────────────────────────────────────────────
  const getHeaders = useCallback(() => candidateHeaders(sessionId), [sessionId])
  const liveCommandRef = useRef(false)
  const endingRef = useRef(false)
  const finishRef = useRef(null)

  const handleData = useCallback((msg, from) => {
    const cmd = roomCommand(msg, from)
    if (!cmd) return
    if (cmd.end) {
      finishRef.current?.()
      return
    }
    if (cmd.mode) {
      liveCommandRef.current = true
      setMode(cmd.mode)
    }
    if ('problem' in cmd) {
      liveCommandRef.current = true
      setProblem(cmd.problem)
    }
  }, [])
  const handleNotepad = useCallback((bytes, from) => sync.receive(bytes, from), [sync])

  const call = useCallRoom({
    connection,
    localStream: recorder.stream,
    onData: handleData,
    onNotepad: handleNotepad,
    onRemoteAudio: recorder.mixInTrack,
  })
  useEffect(() => {
    sync.setTransport(call.sendNotepad)
  }, [sync, call.sendNotepad])

  const mic = useMicRecorder({
    sessionId,
    track: call.micTrack,
    speaker: 'candidate',
    displayName: view?.candidate_name,
    identity: connection?.identity,
    getHeaders,
  })
  const stopMic = mic.stop

  // control:end — upload both recordings, then thank the candidate.
  const finish = useCallback(async () => {
    if (endingRef.current) return
    endingRef.current = true
    setProctoringActive(false)
    setPhase('saving')
    await Promise.allSettled([stopMic(), finalizeRecording()])
    setConnection(null)
    setPhase('ended')
  }, [stopMic, finalizeRecording])
  useEffect(() => {
    finishRef.current = finish
  }, [finish])

  // Another tab / device took over: close this page without uploading.
  const supersededRef = useRef(false)
  const supersede = useCallback(() => {
    if (supersededRef.current) return
    supersededRef.current = true
    finalizedRef.current = true
    endingRef.current = true
    setProctoringActive(false)
    stopMic()
    recorderRef.current?.stop?.()?.catch?.(() => {})
    setConnection(null)
    setPhase('superseded')
  }, [stopMic])

  // ── loading ──────────────────────────────────────────────────────────────
  useEffect(() => {
    let alive = true
    fetchCandidateView(sessionId)
      .then((data) => {
        if (!alive) return
        setView(data)
        if (data.status === 'completed' || data.status === 'evaluating') setPhase('ended')
        else if (data.status === 'canceled') setPhase('expired')
        else setPhase('lobby')
      })
      .catch((e) => {
        if (!alive) return
        setErrMsg(
          e.status === 401 || e.status === 403
            ? 'This interview link is invalid or has expired. Please open the link from your invitation email, or contact your HR team.'
            : e.message,
        )
        setPhase('error')
      })
    return () => { alive = false }
  }, [sessionId])

  const startPreview = preview.start
  useEffect(() => {
    if (phase === 'lobby') startPreview()
  }, [phase, startPreview])

  // ── while live ───────────────────────────────────────────────────────────
  useEffect(() => {
    if (phase !== 'live' || call.status !== 'connected') return undefined
    const timer = setTimeout(() => setProctoringActive(true), PROCTORING_DELAY_MS)
    return () => clearTimeout(timer)
  }, [phase, call.status])

  useProctoring(sessionId, proctoringActive, recorder.stream)

  // The notepad: ask the room for it on (re)connect, and now and then.
  useEffect(() => {
    if (call.status !== 'connected') return undefined
    sync.requestSync()
    const timer = setInterval(() => sync.requestSync(), RESYNC_MS)
    return () => clearInterval(timer)
  }, [call.status, call.reconnects, sync])

  // A reload mid-session: the screen the interviewer left it on (their live
  // ui:mode / ui:problem wins when it arrives first).
  useEffect(() => {
    if (call.status !== 'connected') return undefined
    let alive = true
    fetchNotepad(sessionId, candidateHeaders(sessionId))
      .then((pad) => {
        if (!alive || !pad?.updated_at || liveCommandRef.current) return
        setMode(pad.mode === 'coding' ? 'coding' : 'qa')
        setProblem(problemOf(pad.problem))
      })
      .catch(() => {})
    return () => { alive = false }
  }, [call.status, sessionId])

  // The one-tab lease, renewed while the call is open.
  useEffect(() => {
    if (phase !== 'joining' && phase !== 'live') return undefined
    const timer = setInterval(() => {
      renewSession(sessionId).then((held) => {
        if (held === false) supersede()
      })
    }, HEARTBEAT_MS)
    return () => clearInterval(timer)
  }, [phase, sessionId, supersede])

  // Dropped out of the room for good (LiveKit gave up, or a takeover kicked
  // this tab): superseded when the lease is gone, else offer a rejoin.
  useEffect(() => {
    if (phase !== 'live' || call.status !== 'disconnected' || endingRef.current) return
    renewSession(sessionId).then((held) => {
      if (held === false) supersede()
    })
  }, [phase, call.status, sessionId, supersede])

  // Last resort: page hide uploads the camera recording and frees the lease
  // (the mic recorder sends its own part).
  useEffect(() => {
    const onHide = () => {
      if (supersededRef.current) return
      finalizeRecording()
      releaseSession(sessionId)
    }
    window.addEventListener('pagehide', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      finalizeRecording()
    }
  }, [finalizeRecording, sessionId])

  async function join({ takeover = false } = {}) {
    setErrMsg('')
    let lease
    try {
      lease = await acquireSession(sessionId, { takeover })
    } catch {
      setErrMsg('Could not reach the server. Check your connection and try again.')
      return
    }
    if (!lease.ok) {
      if (lease.code === 'session_active') setPhase('locked')
      else setErrMsg('Could not open the interview. Please reload the page.')
      return
    }
    preview.stop()
    setPhase('joining')
    finalizedRef.current = false
    const started = await recorder.start()
    if (!started) {
      setErrMsg('Camera and microphone access is required to join. Allow them in your browser, then try again.')
      setPhase('lobby')
      return
    }
    markRecordingStarted(sessionId)
    try {
      setConnection(await fetchCallToken(sessionId))
      setPhase('live')
    } catch (err) {
      recorder.stop().catch(() => {}) // not in the call: nothing worth uploading
      joinFailed(err)
    }
  }

  async function rejoin() {
    setErrMsg('')
    try {
      setConnection(await fetchCallToken(sessionId))
    } catch (err) {
      joinFailed(err)
    }
  }

  function joinFailed(err) {
    const code = err?.detail?.code
    if (err?.status === 403 && code === 'session_not_open') {
      setOpensAt(err.detail.opens_at ?? null)
      setPhase('not_yet')
    } else if (err?.status === 410) {
      setPhase('expired')
    } else if (err?.status === 409 && code === 'session_active') {
      setPhase('locked')
    } else if (err?.status === 409) {
      setPhase('ended')
    } else {
      setErrMsg(err?.message || 'Could not join the call.')
      setPhase('error')
    }
  }

  const collectDiagnostics = useCallback(() => ticketDiagnostics({
    livekitStatus: call.status, reconnects: call.reconnects, mode, micMuted: !call.micOn,
    userAgent: navigator.userAgent, online: navigator.onLine,
  }), [call.status, call.reconnects, call.micOn, mode])

  // ── screens ──────────────────────────────────────────────────────────────
  const shell = (body) => (
    <div className="call-page">
      <header className="call-header">
        <span className="call-header__brand"><Icon name="video" size={16} /> VoxHire Interview</span>
        {view && (
          <span className="call-header__meta">
            {view.candidate_name} · {view.position}
          </span>
        )}
      </header>
      <div className="call-center">{body}</div>
    </div>
  )

  if (phase === 'loading') return shell(<Spinner size={28} />)
  if (phase === 'error') {
    return shell(<><h2>Unable to open the interview</h2><p>{errMsg || 'Please contact your HR team.'}</p></>)
  }
  if (phase === 'not_yet') {
    return shell(
      <>
        <Icon name="clock" size={28} />
        <h2>It&apos;s not time yet</h2>
        <p>
          {opensAt
            ? `The interview room opens at ${new Date(opensAt).toLocaleString()}.`
            : 'Please join at the scheduled time.'}
        </p>
        <button type="button" className="btn btn--ghost" onClick={() => setPhase('lobby')}>Back</button>
      </>,
    )
  }
  if (phase === 'expired') {
    return shell(<><h2>This interview link has expired</h2><p>Please contact your HR team to schedule a new interview.</p></>)
  }
  if (phase === 'locked') {
    return shell(
      <>
        <Icon name="shield" size={28} />
        <h2>The interview is open in another tab or device</h2>
        <p>Continue here to move the interview to this tab; the other one will close.</p>
        <button type="button" className="btn btn--primary" onClick={() => join({ takeover: true })}>Continue here</button>
        {errMsg && <p className="call-error">{errMsg}</p>}
      </>,
    )
  }
  if (phase === 'superseded') {
    return shell(<><h2>The interview continues in another tab</h2><p>You can close this one.</p></>)
  }
  if (phase === 'saving') {
    return shell(
      <>
        <Spinner size={32} />
        <h2>Saving your session…</h2>
        <p>Please keep this page open for a few seconds while your recording uploads.</p>
      </>,
    )
  }
  if (phase === 'ended') {
    return shell(
      <>
        <Icon name="check" size={30} />
        <h2>The interview is over</h2>
        <p>Thank you{view?.candidate_name ? `, ${view.candidate_name}` : ''}. HR will review it and get back to you soon.</p>
      </>,
    )
  }
  if (phase === 'lobby') {
    return shell(
      <>
        <h2>Ready to join, {view?.candidate_name || 'candidate'}?</h2>
        <p>Check your camera and microphone, then join the call with your interviewer.</p>
        <DeviceCheck stream={preview.stream} error={preview.error} onStart={startPreview} name={view?.candidate_name} />
        <button type="button" className="btn btn--primary" onClick={() => join()} disabled={!preview.stream}>
          <Icon name="video" size={15} /> Join interview
        </button>
        <p>
          Your camera and microphone are recorded during the interview, and the session is monitored
          for integrity (leaving the tab, looking away, other people or devices in view).
        </p>
        {errMsg && <p className="call-error">{errMsg}</p>}
      </>,
    )
  }

  // joining / live
  const remote = call.participants
  const coding = mode === 'coding'
  return (
    <div className="call-page">
      <header className="call-header">
        <span className="call-header__brand"><Icon name="video" size={16} /> VoxHire Interview</span>
        <span className="call-header__meta">
          {recorder.recording && <span className="call-rec">Recording</span>}
          <span>{view?.candidate_name} · {view?.position}</span>
          <span className={`call-status call-status--${call.status}`}>{statusLabel(call.status)}</span>
        </span>
      </header>

      <main className={`call-main ${coding ? 'call-main--split' : 'call-main--stage'}`}>
        <section className="call-stage">
          {remote.length ? (
            <div className="call-grid">
              {remote.map((p) => (
                <VideoTile
                  key={p.identity}
                  track={p.videoTrack}
                  name={p.name}
                  micMuted={p.micMuted}
                  speaking={p.speaking}
                  size="big"
                />
              ))}
            </div>
          ) : (
            <div className="call-waiting">
              <Spinner size={26} />
              {call.status === 'connected' ? 'Waiting for your interviewer to join…' : 'Connecting…'}
            </div>
          )}
          <div className="call-strip">
            <VideoTile stream={call.camOn ? recorder.stream : null} name={view?.candidate_name || 'You'} label="you" micMuted={!call.micOn} mirror />
          </div>
        </section>

        {coding && (
          <section className="call-work">
            <div className="call-problem">
              {problem ? (
                <>
                  <h3>{problem.title || 'Problem'}</h3>
                  <Markdown>{problem.statement}</Markdown>
                </>
              ) : (
                <p className="call-hint">Your interviewer will show a problem here.</p>
              )}
            </div>
            <NotepadEditor sync={sync} placeholder="Write your solution here. Your interviewer sees it as you type." />
          </section>
        )}
      </main>

      <CallControls
        micOn={call.micOn}
        camOn={call.camOn}
        onToggleMic={call.toggleMic}
        onToggleCam={call.toggleCam}
        disabled={call.status !== 'connected'}
      >
        {call.publishError && (
          <span role="alert" style={{ color: '#ff6b6b', fontSize: 13, alignSelf: 'center' }}>
            {call.publishError}
          </span>
        )}
        {call.audioBlocked && (
          <button type="button" className="call-btn" onClick={call.enableAudio}>
            <Icon name="volume" size={16} /> Enable audio
          </button>
        )}
        {call.status === 'disconnected' && (
          <button type="button" className="call-btn" onClick={rejoin}>
            <Icon name="refresh" size={16} /> Reconnect
          </button>
        )}
        {!call.camOn && <span className="call-hint">Your camera is hidden from the interviewer; the session recording continues.</span>}
        {errMsg && <span className="call-error">{errMsg}</span>}
      </CallControls>

      <TicketButton interviewId={sessionId} language={view?.language} diagnostics={collectDiagnostics} />
    </div>
  )
}

function statusLabel(status) {
  return {
    connected: 'Live',
    connecting: 'Connecting…',
    reconnecting: 'Reconnecting…',
    disconnected: 'Disconnected',
    failed: 'Connection failed',
  }[status] ?? 'Offline'
}
