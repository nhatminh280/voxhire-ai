import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon, Spinner } from '@/components/icons.jsx'
import Markdown from '@/components/Markdown.jsx'
import CallControls from '@/components/call/CallControls.jsx'
import DeviceCheck from '@/components/call/DeviceCheck.jsx'
import NotepadEditor from '@/components/call/NotepadEditor.jsx'
import VideoTile from '@/components/call/VideoTile.jsx'
import '@/components/call/call.css'
import { fetchInterviewerView, interviewerHeaders, joinAsInterviewer } from '@/api/interviewer.js'
import {
  endCall,
  fetchBankProblems,
  fetchIntegrity,
  fetchNotepad,
  fetchNotes,
  saveNotepad,
  saveNotes,
} from '@/api/live.js'
import { useCallRoom } from '@/hooks/useCallRoom.js'
import { useMediaPreview } from '@/hooks/useMediaPreview.js'
import { useMicRecorder } from '@/hooks/useMicRecorder.js'
import {
  applyViolation,
  clockTime,
  feedFromEvents,
  initialFeed,
  eventLabel,
  kindLabel,
  problemOf,
  roomCommand,
  splitTiles,
} from '@/utils/callRoom.js'
import { NotepadSync } from '@/utils/notepadSync.js'

const NOTEPAD_SAVE_MS = 3000
const NOTES_SAVE_MS = 2000
const RESYNC_MS = 30_000
// A fresh room holds no notepad: the saved text is put back when no peer
// answered the sync request by then (jittered so two interviewers joining
// together do not both seed it).
const SEED_WAIT_MS = 1500
const SEED_JITTER_MS = 1500

const SESSION_LABELS = { technical: 'Technical interview', screening: 'Screening' }

// The interviewer's side of a human-led session (SOW-13 B7 human mode, B9),
// opened from the interviewer link once a name was typed (InterviewerJoin).
// A two-way call with the candidate; on the left the work: a technical
// session switches between QA (notes) and Coding (a bank problem shown to
// the candidate + the shared notepad), a human-mode screening has QA only
// with HR's question script. The notepad and the notes are saved every few
// seconds; the right column is the live integrity feed. "End interview"
// ends the call for everyone. The mic is recorded on its own (transcript).
export default function InterviewerRoom({ sessionId, name }) {
  // loading | lobby | joining | live | ended | error
  const [phase, setPhase] = useState('loading')
  const [view, setView] = useState(null)
  const [errMsg, setErrMsg] = useState('')
  const [connection, setConnection] = useState(null)
  const [mode, setMode] = useState('qa')
  const [problem, setProblem] = useState(null)
  const [notes, setNotes] = useState('')
  const [notesState, setNotesState] = useState('saved') // saved | dirty | saving | failed
  const [notepadState, setNotepadState] = useState('saved')
  const [bank, setBank] = useState(null) // null = not loaded
  const [bankLoading, setBankLoading] = useState(false)
  const [pickedId, setPickedId] = useState('')
  const [feed, setFeed] = useState(initialFeed)
  const [confirmEnd, setConfirmEnd] = useState(false)
  const [ending, setEnding] = useState(false)
  const [sync] = useState(() => new NotepadSync())
  const preview = useMediaPreview()

  const technical = view?.session?.type === 'technical'
  const savedPadRef = useRef(null) // the notepad as loaded (seeded into an empty room)
  const modeRef = useRef('qa')
  const problemRef = useRef(null)
  const notesRef = useRef('')
  const canSaveRef = useRef(false) // false until the notepad was synced or seeded
  const padTimerRef = useRef(null)
  const notesTimerRef = useRef(null)
  const endedRef = useRef(false)
  const finishRef = useRef(null)

  useEffect(() => { modeRef.current = mode }, [mode])
  useEffect(() => { problemRef.current = problem }, [problem])
  useEffect(() => { notesRef.current = notes }, [notes])

  // ── loading ──────────────────────────────────────────────────────────────
  useEffect(() => {
    let alive = true
    const headers = interviewerHeaders(sessionId)
    Promise.all([
      fetchInterviewerView(sessionId),
      fetchNotepad(sessionId, headers).catch(() => null),
      fetchNotes(sessionId).catch(() => null),
    ])
      .then(([data, pad, saved]) => {
        if (!alive) return
        setView(data)
        savedPadRef.current = pad
        if (data.session?.type === 'technical' && pad?.updated_at) {
          setMode(pad.mode === 'coding' ? 'coding' : 'qa')
          setProblem(problemOf(pad.problem))
        }
        setNotes(saved?.text ?? '')
        const status = data.session?.status
        setPhase(status === 'completed' || status === 'evaluating' || status === 'canceled' ? 'ended' : 'lobby')
      })
      .catch((e) => {
        if (!alive) return
        setErrMsg(
          e.status === 401 || e.status === 403
            ? 'This interviewer link is invalid or has expired. Please ask HR for a new invitation.'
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

  // ── saving the notepad and the notes ─────────────────────────────────────
  const saveNotepadNow = useCallback(async () => {
    clearTimeout(padTimerRef.current)
    padTimerRef.current = null
    if (!canSaveRef.current) return
    setNotepadState('saving')
    try {
      await saveNotepad(sessionId, { text: sync.value, mode: modeRef.current, problem: problemRef.current })
      setNotepadState('saved')
    } catch {
      setNotepadState('failed')
    }
  }, [sessionId, sync])

  const scheduleNotepadSave = useCallback(() => {
    if (!canSaveRef.current) return
    setNotepadState('dirty')
    clearTimeout(padTimerRef.current)
    padTimerRef.current = setTimeout(saveNotepadNow, NOTEPAD_SAVE_MS)
  }, [saveNotepadNow])

  const saveNotesNow = useCallback(async () => {
    clearTimeout(notesTimerRef.current)
    notesTimerRef.current = null
    setNotesState('saving')
    try {
      await saveNotes(sessionId, notesRef.current)
      setNotesState('saved')
    } catch {
      setNotesState('failed')
    }
  }, [sessionId])

  function editNotes(value) {
    setNotes(value)
    notesRef.current = value
    setNotesState('dirty')
    clearTimeout(notesTimerRef.current)
    notesTimerRef.current = setTimeout(saveNotesNow, NOTES_SAVE_MS)
  }

  const flushSaves = useCallback(async () => {
    const pending = []
    if (padTimerRef.current) pending.push(saveNotepadNow())
    if (notesTimerRef.current) pending.push(saveNotesNow())
    await Promise.allSettled(pending)
  }, [saveNotepadNow, saveNotesNow])

  // Every change of the notepad — the candidate's typing too — is saved.
  useEffect(() => {
    const onChange = () => scheduleNotepadSave()
    sync.text.observe(onChange)
    return () => sync.text.unobserve(onChange)
  }, [sync, scheduleNotepadSave])

  useEffect(() => () => {
    clearTimeout(padTimerRef.current)
    clearTimeout(notesTimerRef.current)
  }, [])

  // ── the call ─────────────────────────────────────────────────────────────
  const handleData = useCallback((msg, from) => {
    const cmd = roomCommand(msg, from)
    if (!cmd) return
    if (cmd.end) finishRef.current?.()
    else if (cmd.violation) setFeed((f) => applyViolation(f, cmd.violation, Date.now() / 1000))
    else if (cmd.mode) setMode(cmd.mode) // another interviewer switched
    else if ('problem' in cmd) setProblem(cmd.problem)
  }, [])
  const handleNotepad = useCallback((bytes, from) => sync.receive(bytes, from), [sync])

  const call = useCallRoom({
    connection,
    localStream: preview.stream,
    onData: handleData,
    onNotepad: handleNotepad,
    onParticipantJoined: (identity) => resendScreen(identity),
  })
  const sendJson = call.sendJson
  useEffect(() => {
    sync.setTransport(call.sendNotepad)
  }, [sync, call.sendNotepad])

  // Someone joined (the candidate after a reload): show them the screen.
  function resendScreen(identity) {
    sendJson({ type: 'ui:mode', mode: modeRef.current }, identity)
    if (problemRef.current) sendJson({ type: 'ui:problem', problem: problemRef.current }, identity)
  }

  const getHeaders = useCallback(() => interviewerHeaders(sessionId), [sessionId])
  const mic = useMicRecorder({
    sessionId,
    track: call.micTrack,
    speaker: 'interviewer',
    displayName: name,
    identity: connection?.identity,
    getHeaders,
  })
  const stopMic = mic.stop
  const stopPreview = preview.stop

  // The call ended (by us, another interviewer or HR): save, upload, close.
  const finish = useCallback(async () => {
    if (endedRef.current) return
    endedRef.current = true
    await Promise.allSettled([flushSaves(), stopMic()])
    setConnection(null)
    stopPreview()
    setPhase('ended')
  }, [flushSaves, stopMic, stopPreview])
  useEffect(() => {
    finishRef.current = finish
  }, [finish])

  // The notepad: ask the room on (re)connect, then now and then. When the
  // room has no text by then (nobody there, or a candidate who reloaded
  // too), the saved text comes back.
  useEffect(() => {
    if (call.status !== 'connected') return undefined
    sync.requestSync()
    const resync = setInterval(() => sync.requestSync(), RESYNC_MS)
    const seed = setTimeout(() => {
      if (canSaveRef.current) return // seeded on this page's first connect only
      const saved = savedPadRef.current?.text || ''
      sync.seedIfEmpty(saved)
      canSaveRef.current = true
      if (sync.value !== saved) scheduleNotepadSave() // the room had newer text
    }, SEED_WAIT_MS + Math.random() * SEED_JITTER_MS)
    return () => {
      clearInterval(resync)
      clearTimeout(seed)
    }
  }, [call.status, call.reconnects, sync, scheduleNotepadSave])

  // What the integrity feed missed before this page (a reload): best effort.
  useEffect(() => {
    if (phase !== 'live') return undefined
    let alive = true
    fetchIntegrity(sessionId)
      .then((data) => {
        if (!alive || !data?.events?.length) return
        // Live messages that came first go on top again, oldest first.
        setFeed((live) => [...live.events].reverse().reduce(
          (feed, e) => applyViolation(feed, { ...e, event_id: e.id, started_at: e.at }, e.at),
          feedFromEvents(data.events, Date.now() / 1000),
        ))
      })
      .catch(() => {})
    return () => { alive = false }
  }, [phase, sessionId])

  // ── actions ──────────────────────────────────────────────────────────────
  async function join() {
    setErrMsg('')
    setPhase('joining')
    try {
      const joined = await joinAsInterviewer(sessionId, name)
      setConnection({ url: joined.url, token: joined.token, identity: joined.identity })
      setPhase('live')
    } catch (err) {
      setErrMsg(err?.message || 'Could not join the call.')
      setPhase('lobby')
    }
  }

  async function rejoin() {
    setErrMsg('')
    try {
      const joined = await joinAsInterviewer(sessionId, name)
      setConnection({ url: joined.url, token: joined.token, identity: joined.identity })
    } catch (err) {
      setErrMsg(err?.message || 'Could not rejoin the call.')
    }
  }

  function switchMode(next) {
    if (next === modeRef.current) return
    modeRef.current = next
    setMode(next)
    sendJson({ type: 'ui:mode', mode: next })
    scheduleNotepadSave()
  }

  async function loadBank() {
    setBankLoading(true)
    try {
      const problems = await fetchBankProblems(sessionId)
      setBank(problems)
      if (problems.length) setPickedId((id) => id || problems[0].id)
    } catch (err) {
      setErrMsg(err.message)
    } finally {
      setBankLoading(false)
    }
  }

  function showProblem(picked) {
    const shown = { id: picked.id, title: picked.title, statement: picked.statement }
    problemRef.current = shown
    setProblem(shown)
    if (modeRef.current !== 'coding') switchMode('coding')
    sendJson({ type: 'ui:problem', problem: shown })
    if (picked.starter_code) sync.seedIfEmpty(picked.starter_code)
    scheduleNotepadSave()
  }

  function hideProblem() {
    problemRef.current = null
    setProblem(null)
    sendJson({ type: 'ui:problem', problem: null })
    scheduleNotepadSave()
  }

  async function endInterview() {
    setEnding(true)
    setErrMsg('')
    await flushSaves()
    try {
      await endCall(sessionId)
    } catch (err) {
      if (err?.status !== 409) { // 409: already over — close as well
        setErrMsg(err?.message || 'Could not end the interview.')
        setEnding(false)
        setConfirmEnd(false)
        return
      }
    }
    setConfirmEnd(false)
    await finish()
  }

  // ── screens ──────────────────────────────────────────────────────────────
  const title = SESSION_LABELS[view?.session?.type] ?? 'Interview'
  const header = (extra) => (
    <header className="call-header">
      <span className="call-header__brand"><Icon name="video" size={16} /> VoxHire · {title}</span>
      <span className="call-header__meta">
        {view && <span>{view.candidate?.name} · {view.candidate?.position}</span>}
        {extra}
      </span>
    </header>
  )
  const page = (body) => (
    <div className="call-page">
      {header(null)}
      <div className="call-center">{body}</div>
    </div>
  )

  if (phase === 'loading') return page(<Spinner size={28} />)
  if (phase === 'error') return page(<><h2>Unable to open the session</h2><p>{errMsg}</p></>)
  if (phase === 'ended') {
    return page(
      <>
        <Icon name="check" size={30} />
        <h2>The interview has ended</h2>
        <p>Thank you, {name}. The AI report and the transcript are prepared for HR.</p>
      </>,
    )
  }
  if (phase === 'lobby' || phase === 'joining') {
    return page(
      <>
        <h2>Welcome, {name}</h2>
        <p>
          {title} with {view?.candidate?.name || 'the candidate'} ({view?.candidate?.position}). Check your
          camera and microphone, then join.
        </p>
        <DeviceCheck stream={preview.stream} error={preview.error} onStart={startPreview} name={name} />
        <button type="button" className="btn btn--primary" onClick={join} disabled={!preview.stream || phase === 'joining'}>
          {phase === 'joining' ? <Spinner size={14} /> : <Icon name="video" size={15} />} Join call
        </button>
        <p>Your microphone is recorded for the interview transcript.</p>
        {errMsg && <p className="call-error">{errMsg}</p>}
      </>,
    )
  }

  // live
  const { candidate, others } = splitTiles(call.participants)
  const questions = view?.questions ?? []
  const picked = bank?.find((p) => p.id === pickedId) ?? null
  const coding = technical && mode === 'coding'

  return (
    <div className="call-page">
      {header(
        <>
          <span className={`call-status call-status--${call.status}`}>{call.status === 'connected' ? 'Live' : call.status}</span>
          <button type="button" className="call-btn call-btn--danger" onClick={() => setConfirmEnd(true)}>
            End interview
          </button>
        </>,
      )}

      <main className="call-main call-main--interviewer">
        <section className="call-panel">
          {technical && (
            <div className="call-segment" role="tablist" aria-label="Interview mode">
              {['qa', 'coding'].map((m) => (
                <button
                  key={m}
                  type="button"
                  role="tab"
                  aria-selected={mode === m}
                  className={mode === m ? 'is-active' : ''}
                  onClick={() => switchMode(m)}
                >
                  {m === 'qa' ? 'QA' : 'Coding'}
                </button>
              ))}
            </div>
          )}

          {coding ? (
            <>
              <h3 className="call-panel__title">Problem</h3>
              {bank === null ? (
                <button type="button" className="btn btn--ghost btn--sm" onClick={loadBank} disabled={bankLoading}>
                  {bankLoading ? <Spinner size={14} /> : <Icon name="search" size={14} />} Pick a problem from the bank
                </button>
              ) : (
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <select
                    className="select"
                    value={pickedId}
                    onChange={(e) => setPickedId(e.target.value)}
                    style={{ flex: 1, minWidth: 160 }}
                    aria-label="Bank problem"
                  >
                    {!bank.length && <option value="">No approved coding problems</option>}
                    {bank.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.title}{p.difficulty ? ` (${p.difficulty})` : ''}
                      </option>
                    ))}
                  </select>
                  <button type="button" className="btn btn--primary btn--sm" disabled={!picked} onClick={() => showProblem(picked)}>
                    Show to candidate
                  </button>
                </div>
              )}
              {problem ? (
                <div className="call-problem">
                  <h3>{problem.title}</h3>
                  <Markdown>{problem.statement}</Markdown>
                  <button type="button" className="btn btn--ghost btn--sm" onClick={hideProblem}>Hide from candidate</button>
                </div>
              ) : picked ? (
                <div className="call-problem">
                  <p className="call-hint">Preview — not shown to the candidate yet.</p>
                  <h3>{picked.title}</h3>
                  <Markdown>{picked.statement}</Markdown>
                </div>
              ) : null}
              <h3 className="call-panel__title">Shared notepad · {saveLabel(notepadState)}</h3>
              <NotepadEditor sync={sync} placeholder="Shared with the candidate — both of you can type here." />
            </>
          ) : (
            <>
              {questions.length > 0 && (
                <>
                  <h3 className="call-panel__title">Questions</h3>
                  <ol className="call-questions call-panel__scroll">
                    {questions.map((q) => <li key={q.id}>{q.text}</li>)}
                  </ol>
                </>
              )}
              <h3 className="call-panel__title">Your notes · {saveLabel(notesState)}</h3>
              <textarea
                className="textarea call-notes"
                value={notes}
                onChange={(e) => editNotes(e.target.value)}
                placeholder="Notes for HR — never shown to the candidate."
              />
            </>
          )}
          {errMsg && <p className="call-error">{errMsg}</p>}
        </section>

        <section className="call-stage">
          {candidate ? (
            <VideoTile
              track={candidate.videoTrack}
              name={candidate.name}
              label="candidate"
              micMuted={candidate.micMuted}
              speaking={candidate.speaking}
              size="big"
            />
          ) : (
            <div className="call-waiting">
              <Spinner size={26} />
              {call.status === 'connected' ? 'Waiting for the candidate to join…' : 'Connecting…'}
            </div>
          )}
          <div className="call-strip">
            {others.map((p) => (
              <VideoTile key={p.identity} track={p.videoTrack} name={p.name} micMuted={p.micMuted} speaking={p.speaking} />
            ))}
            <VideoTile stream={call.camOn ? preview.stream : null} name={name} label="you" micMuted={!call.micOn} mirror />
          </div>
        </section>

        <aside className="call-panel">
          <h3 className="call-panel__title">Integrity · {feed.total}</h3>
          {feed.total > 0 && (
            <div className="call-counts">
              {Object.entries(feed.counts).map(([kind, n]) => (
                <span key={kind} className="call-count">{kindLabel(kind)} × {n}</span>
              ))}
            </div>
          )}
          <ul className="call-feed call-panel__scroll">
            {feed.events.map((e) => (
              <li key={e.id} className={e.severity === 'high' ? 'call-feed__high' : undefined} title={e.detail}>
                <span>{eventLabel(e)}</span>
                <span>{clockTime(e.at)}</span>
              </li>
            ))}
          </ul>
          {!feed.total && <p className="call-hint">Nothing flagged so far.</p>}
        </aside>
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
        {(call.status === 'disconnected' || call.status === 'failed') && (
          <button type="button" className="call-btn" onClick={rejoin}>
            <Icon name="refresh" size={16} /> Reconnect
          </button>
        )}
      </CallControls>

      {confirmEnd && (
        <div className="call-modal" role="dialog" aria-modal="true">
          <div className="call-modal__box">
            <h2 style={{ margin: 0, fontSize: 16 }}>End the interview?</h2>
            <p className="call-hint">
              The call ends for everyone, the recordings are saved, and the AI report and transcript are
              prepared for HR. This cannot be undone.
            </p>
            <div className="call-modal__actions">
              <button type="button" className="btn btn--ghost" onClick={() => setConfirmEnd(false)} disabled={ending}>
                Cancel
              </button>
              <button type="button" className="call-btn call-btn--danger" onClick={endInterview} disabled={ending}>
                {ending ? 'Ending…' : 'End interview'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function saveLabel(state) {
  return { saved: 'saved', dirty: 'editing…', saving: 'saving…', failed: 'not saved — retrying on the next change' }[state] ?? ''
}
