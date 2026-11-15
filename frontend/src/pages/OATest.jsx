import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchOA, runOATests, saveOAAnswers, saveOACode, startOA, submitOA } from '@/api/oa.js'
import { Spinner } from '@/components/icons.jsx'
import TicketButton from '@/components/TicketButton.jsx'
import OACodeTask from '@/components/oa/OACodeTask.jsx'
import OALobby from '@/components/oa/OALobby.jsx'
import OANavigator from '@/components/oa/OANavigator.jsx'
import OAQuizCard from '@/components/oa/OAQuizCard.jsx'
import OAScreen from '@/components/oa/OAScreen.jsx'
import OASubmitDialog from '@/components/oa/OASubmitDialog.jsx'
import OATopBar from '@/components/oa/OATopBar.jsx'
import { useCameraRecorder } from '@/hooks/useCameraRecorder.js'
import { useProctoring } from '@/hooks/useProctoring.js'
import { HEARTBEAT_MS, acquireSession, releaseSession, renewSession } from '@/utils/candidateSession.js'
import { markRecordingStarted, uploadChunk, uploadRecording } from '@/utils/interviews.js'
import {
  clockOffset,
  emptyQueue,
  flushDue,
  formatCountdown,
  hasPending,
  navigatorEntries,
  neighbour,
  progressOf,
  queueAnswer,
  queueCode,
  requeue,
  screenFor,
  secondsLeft,
  submitWarning,
  takeBatch,
  withPending,
} from '@/utils/oaTest.js'
import { ticketDiagnostics } from '@/utils/tickets.js'

const TICK_MS = 1000
// Write errors that mean the test is over for this page.
const ENDED = new Set(['oa_submitted', 'session_closed'])

function startErrorText(err) {
  switch (err?.code) {
    case 'session_not_open': {
      const at = err.detail?.opens_at ? new Date(err.detail.opens_at).toLocaleString() : null
      return at ? `The test opens at ${at}. Please come back then.` : 'The test is not open yet.'
    }
    case 'session_expired':
      return 'This test link has expired. Please contact HR.'
    case 'draft_not_approved':
      return 'This test has not been opened yet. Please contact HR.'
    case 'session_closed':
      return 'This test is no longer available.'
    case 'oa_empty':
      return 'This test has no questions yet. Please contact HR.'
    default:
      return err?.message || 'Could not start the test. Please try again.'
  }
}

function loadErrorText(err) {
  if (err?.code === 'draft_not_approved') {
    return { title: 'The test is not open yet', body: 'HR has not opened this test yet. Use the link in your invitation email when it arrives.' }
  }
  if (err?.status === 401 || err?.status === 403) {
    return { title: 'This link is not valid', body: 'Open the test from the link in your invitation email. If it still fails, contact HR.' }
  }
  if (err?.code === 'not_an_oa') {
    return { title: 'Wrong link', body: 'This link does not open an online assessment.' }
  }
  return { title: 'The test could not be loaded', body: 'Check your internet connection and reload the page.' }
}

const bannerStyle = {
  padding: '8px 20px', fontSize: 13, color: '#04150b', background: '#fbbf24', textAlign: 'center',
}

// The candidate's OA test (SOW-13 B4, §5.2), Codility-like: a lobby (rules,
// camera check, consent), then the running test — top bar with the server
// countdown, the question navigator, quiz cards and coding tasks with an
// editor and "Run tests" — autosaved, submitted by the candidate or at 0:00.
// The camera is recorded and proctoring is on while the test runs.
export default function OATest({ sessionId }) {
  const [view, setView] = useState(null)
  const [screen, setScreen] = useState('loading')
  const [offset, setOffset] = useState(0)
  const [nowMs, setNowMs] = useState(0)
  const [answers, setAnswers] = useState({})
  const [code, setCode] = useState({})
  const [current, setCurrent] = useState(null)
  const [busy, setBusy] = useState(false)
  const [startError, setStartError] = useState(null)
  const [loadError, setLoadError] = useState(null)
  const [saveState, setSaveState] = useState('idle')
  const [confirming, setConfirming] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState(null)
  const [runs, setRuns] = useState({})

  const queueRef = useRef(emptyQueue()) // edits not saved yet
  const flushingRef = useRef(null) // the save in flight
  const flushRef = useRef(null)
  const autoSubmitRef = useRef(null)
  const submittingRef = useRef(false)
  const recordingRef = useRef(false) // this page's recording is running
  const recorderRef = useRef(null)

  // A view from the server: the clock offset, and the saved work under any
  // edit still waiting to be saved.
  const receive = useCallback((v) => {
    setView(v)
    setOffset(clockOffset(v.server_now))
    setNowMs(Date.now())
    setAnswers(withPending(v.answers, queueRef.current.answers))
    setCode(withPending(v.code, queueRef.current.code))
  }, [])

  // ── Recording (the camera + microphone for the whole test) ─────────────────
  const onChunk = useCallback(async (blob, part) => {
    try {
      await uploadChunk(sessionId, blob, part)
    } catch (e) {
      console.warn('[recording] chunk upload failed:', e)
    }
  }, [sessionId])
  const recorder = useCameraRecorder({ onChunk })
  useEffect(() => { recorderRef.current = recorder }, [recorder])

  // Stop the recording and upload it, once per started recording.
  const finishRecording = useCallback(async ({ upload = true } = {}) => {
    if (!recordingRef.current) return
    recordingRef.current = false
    try {
      const blob = await recorderRef.current?.stop()
      // this recorder run's part (SOW-13 P6): a reload is a new part
      if (blob && upload) await uploadRecording(sessionId, blob, recorderRef.current?.getPart?.())
    } catch (e) {
      console.error('[recording] finalize / upload failed:', e)
    }
  }, [sessionId])

  useProctoring(sessionId, screen === 'running', recorder.stream, { gazeThresholdMs: 5000 })

  // ── The test ended elsewhere: another tab, the server, HR ──────────────────
  const supersede = useCallback(() => {
    queueRef.current = emptyQueue()
    finishRecording({ upload: false }) // the other tab records now
    setScreen('superseded')
  }, [finishRecording])

  const endFromServer = useCallback(async () => {
    let latest = null
    try {
      latest = await fetchOA(sessionId)
    } catch { /* shown as closed */ }
    if (latest) receive(latest)
    await finishRecording()
    releaseSession(sessionId)
    setScreen(latest && screenFor(latest) === 'submitted' ? 'submitted' : 'closed')
  }, [sessionId, receive, finishRecording])

  const onWriteError = useCallback((err) => {
    if (err?.code === 'session_superseded') supersede()
    else if (ENDED.has(err?.code)) endFromServer()
    else setSaveState('error')
  }, [supersede, endFromServer])

  // ── Autosave ────────────────────────────────────────────────────────────────
  const flush = useCallback(() => {
    if (flushingRef.current) return flushingRef.current
    if (!hasPending(queueRef.current)) return Promise.resolve()
    const { batch, queue } = takeBatch(queueRef.current)
    queueRef.current = queue
    setSaveState('saving')
    const job = Promise.resolve().then(async () => {
      try {
        if (Object.keys(batch.answers).length) await saveOAAnswers(sessionId, batch.answers)
        for (const [taskId, source] of Object.entries(batch.code)) await saveOACode(sessionId, taskId, source)
        setSaveState(hasPending(queueRef.current) ? 'pending' : 'saved')
      } catch (err) {
        queueRef.current = requeue(queueRef.current, batch)
        onWriteError(err)
      }
    })
    flushingRef.current = job
    job.finally(() => {
      if (flushingRef.current === job) flushingRef.current = null
    })
    return job
  }, [sessionId, onWriteError])
  useEffect(() => { flushRef.current = flush }, [flush])

  const choose = useCallback((itemId, index) => {
    queueRef.current = queueAnswer(queueRef.current, itemId, index, Date.now())
    setAnswers((a) => ({ ...a, [itemId]: index }))
    setSaveState('pending')
  }, [])

  const edit = useCallback((taskId, source) => {
    queueRef.current = queueCode(queueRef.current, taskId, source, Date.now())
    setCode((c) => ({ ...c, [taskId]: source }))
    setSaveState('pending')
  }, [])

  // ── Submit (the candidate, or the timer at 0:00) ────────────────────────────
  const submit = useCallback(async ({ auto = false } = {}) => {
    if (submittingRef.current) return
    submittingRef.current = true
    setSubmitting(true)
    setSubmitError(null)
    if (flushingRef.current) await flushingRef.current
    const { batch, queue } = takeBatch(queueRef.current) // the last edits ride with the submit
    queueRef.current = queue
    try {
      const submitted = await submitOA(sessionId, { ...batch, auto })
      receive(submitted)
      setConfirming(false)
      setScreen('saving')
      await finishRecording()
      releaseSession(sessionId)
      setScreen('submitted')
    } catch (err) {
      queueRef.current = requeue(queueRef.current, batch)
      submittingRef.current = false
      setSubmitting(false)
      if (err?.code === 'session_superseded') supersede()
      else if (ENDED.has(err?.code)) endFromServer()
      else setSubmitError(auto ? 'Time is up — submitting your test, please stay on this page…'
        : err?.message || 'Could not submit. Please try again.')
    }
  }, [sessionId, receive, finishRecording, supersede, endFromServer])
  useEffect(() => { autoSubmitRef.current = () => submit({ auto: true }) }, [submit])

  // ── Load once ───────────────────────────────────────────────────────────────
  useEffect(() => {
    let alive = true
    fetchOA(sessionId)
      .then((v) => {
        if (!alive) return
        receive(v)
        setCurrent(navigatorEntries(v.items, v.answers, v.code)[0]?.key ?? null)
        setScreen(screenFor(v))
      })
      .catch((err) => {
        if (!alive) return
        setLoadError(loadErrorText(err))
        setScreen('error')
      })
    return () => { alive = false }
  }, [sessionId, receive])

  // ── The clock: countdown, autosave, auto-submit at 0:00 ────────────────────
  const deadline = view?.deadline ?? null
  useEffect(() => {
    if (screen !== 'running' && screen !== 'resume') return undefined
    const id = setInterval(() => {
      const t = Date.now()
      setNowMs(t)
      if (screen !== 'running') return
      if (flushDue(queueRef.current, t)) flushRef.current?.()
      if (secondsLeft(deadline, offset, t) === 0) autoSubmitRef.current?.()
    }, TICK_MS)
    return () => clearInterval(id)
  }, [screen, deadline, offset])

  // One tab at a time: renew the lease; losing it means another tab took over.
  useEffect(() => {
    if (screen !== 'running') return undefined
    const id = setInterval(() => {
      renewSession(sessionId).then((held) => { if (held === false) supersede() })
    }, HEARTBEAT_MS)
    return () => clearInterval(id)
  }, [screen, sessionId, supersede])

  // Closing the tab mid-test asks first (the timer keeps running).
  useEffect(() => {
    if (screen !== 'running') return undefined
    const warn = (e) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [screen])

  // Page hide (reload, close): a last save, the recording, the lease.
  useEffect(() => {
    const onHide = () => {
      if (hasPending(queueRef.current)) {
        const { batch, queue } = takeBatch(queueRef.current)
        queueRef.current = queue
        if (Object.keys(batch.answers).length) {
          saveOAAnswers(sessionId, batch.answers, { keepalive: true }).catch(() => {})
        }
        for (const [taskId, source] of Object.entries(batch.code)) {
          saveOACode(sessionId, taskId, source, { keepalive: true }).catch(() => {})
        }
      }
      finishRecording()
      releaseSession(sessionId)
    }
    window.addEventListener('pagehide', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      finishRecording()
    }
  }, [sessionId, finishRecording])

  // Lobby "Start test" / resume "Continue": lease, camera recording, then start.
  async function begin({ takeover = false } = {}) {
    setBusy(true)
    setStartError(null)
    try {
      const lease = await acquireSession(sessionId, { takeover })
      if (!lease.ok) {
        if (lease.code === 'session_active') setScreen('locked')
        else setStartError('Could not open the test. Please reload the page.')
        return
      }
      if (!(await recorder.start())) {
        setStartError('Camera access is required for this test. Allow your camera and microphone, then try again.')
        return
      }
      recordingRef.current = true
      markRecordingStarted(sessionId)
      let started
      try {
        started = await startOA(sessionId)
      } catch (err) {
        await finishRecording({ upload: false })
        if (err?.code === 'session_superseded') supersede()
        else setStartError(startErrorText(err))
        return
      }
      receive(started)
      if (started.state !== 'running') { // over meanwhile (auto-submitted, closed)
        await finishRecording({ upload: false })
        releaseSession(sessionId)
        setScreen(screenFor(started))
        return
      }
      setCurrent((c) => c ?? navigatorEntries(started.items, started.answers, started.code)[0]?.key ?? null)
      setScreen('running')
    } catch {
      setStartError('Could not reach the server. Check your connection and try again.')
    } finally {
      setBusy(false)
    }
  }

  async function runTests(task) {
    const source = code[task.id] ?? task.starter_code
    setRuns((r) => ({ ...r, [task.id]: { ...r[task.id], running: true, error: null } }))
    try {
      const result = await runOATests(sessionId, task.id, source)
      setOffset(clockOffset(result.server_now))
      setRuns((r) => ({ ...r, [task.id]: { running: false, result, error: null } }))
    } catch (err) {
      setRuns((r) => ({ ...r, [task.id]: { ...r[task.id], running: false, error: err?.message || 'The tests could not run.' } }))
      if (err?.code === 'session_superseded' || ENDED.has(err?.code)) onWriteError(err)
    }
  }

  const diagnostics = () => ticketDiagnostics({
    userAgent: navigator.userAgent, online: navigator.onLine, mode: `oa:${screen}`,
  })
  const ticket = <TicketButton interviewId={sessionId} language="en" diagnostics={diagnostics} />

  const items = view?.items ?? { quiz: [], tasks: [] }
  const entries = navigatorEntries(items, answers, code)
  const progress = progressOf(entries)
  const left = secondsLeft(deadline, offset, nowMs)

  if (screen === 'loading') {
    return (
      <div style={{ minHeight: '100vh', display: 'grid', placeItems: 'center', background: 'var(--color-bg)' }}>
        <Spinner size={28} />
      </div>
    )
  }
  if (screen === 'error') {
    return <OAScreen icon="shield" tone="error" title={loadError?.title}>{loadError?.body}</OAScreen>
  }
  if (screen === 'lobby') {
    return (
      <>
        <OALobby view={view} onStart={() => begin()} busy={busy} error={startError} />
        {ticket}
      </>
    )
  }
  if (screen === 'resume') {
    return (
      <>
        <OAScreen icon="clock" tone="warn" title="Your test is in progress" actions={(
          <button type="button" className="btn btn--primary" onClick={() => begin()} disabled={busy}>
            {busy && <Spinner size={16} />}
            Continue test
          </button>
        )}>
          <p style={{ margin: '0 0 8px', fontSize: 26, fontWeight: 700, color: 'var(--color-text)',
            fontVariantNumeric: 'tabular-nums' }}>
            {formatCountdown(left)}
          </p>
          The timer kept running while you were away. Your saved answers are kept; continue to turn your
          camera back on and carry on.
          {startError && <p role="alert" style={{ margin: '10px 0 0', color: '#ff6b6b' }}>{startError}</p>}
        </OAScreen>
        {ticket}
      </>
    )
  }
  if (screen === 'locked') {
    return (
      <OAScreen icon="shield" tone="warn" title="This test is open in another tab or device" actions={(
        <button type="button" className="btn btn--primary" onClick={() => begin({ takeover: true })} disabled={busy}>
          Take over here
        </button>
      )}>
        Only one tab can take the test at a time. Taking over closes the test in the other tab; your saved
        answers are kept.
        {startError && <p role="alert" style={{ margin: '10px 0 0', color: '#ff6b6b' }}>{startError}</p>}
      </OAScreen>
    )
  }
  if (screen === 'superseded') {
    return (
      <OAScreen icon="shield" tone="warn" title="The test continues in another tab">
        This test was opened in another tab or on another device. You can close this window.
      </OAScreen>
    )
  }
  if (screen === 'saving') {
    return (
      <OAScreen icon="refresh" title="Submitting your test…">
        Saving your answers and your recording. Please keep this page open for a moment.
      </OAScreen>
    )
  }
  if (screen === 'submitted') {
    return (
      <OAScreen icon="shield" title="Your answers have been submitted">
        Thank you{view?.candidate_name ? `, ${view.candidate_name}` : ''}. The hiring team will review your
        test and contact you about the next steps. You can now close this window.
      </OAScreen>
    )
  }
  if (screen === 'closed') {
    return (
      <OAScreen icon="shield" tone="warn" title="This test is no longer available">
        {view?.status === 'canceled'
          ? 'This test was cancelled. If you think this is a mistake, please contact HR.'
          : 'The test cannot be taken any more. If you think this is a mistake, please contact HR.'}
      </OAScreen>
    )
  }

  // screen === 'running'
  const entry = entries.find((e) => e.key === current) ?? entries[0] ?? null
  const previous = entry ? neighbour(entries, entry.key, -1) : null
  const next = entry ? neighbour(entries, entry.key, 1) : null
  const task = entry?.kind === 'task' ? items.tasks[entry.index] : null
  return (
    <div style={{ height: '100vh', display: 'flex', flexDirection: 'column', background: 'var(--color-bg)' }}>
      <OATopBar name={view?.candidate_name} position={view?.position} left={left} saveState={saveState}
        stream={recorder.stream} submitting={submitting}
        onSubmit={() => { setSubmitError(null); setConfirming(true) }} />
      {submitError && !confirming && <div role="alert" style={bannerStyle}>{submitError}</div>}
      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>
        <OANavigator entries={entries} current={entry?.key} onSelect={setCurrent} progress={progress} />
        <main style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <div style={{ flex: 1, minHeight: 0, overflowY: task ? 'hidden' : 'auto', padding: task ? 0 : '28px 24px' }}>
            {entry?.kind === 'quiz' && (
              <OAQuizCard item={items.quiz[entry.index]} index={entry.index} total={items.quiz.length}
                choice={answers[entry.id]} onChoose={(i) => choose(entry.id, i)} />
            )}
            {task && (
              <OACodeTask task={task} index={entry.index} total={items.tasks.length}
                code={code[task.id] ?? task.starter_code} onChange={(source) => edit(task.id, source)}
                onRun={() => runTests(task)} run={runs[task.id]} />
            )}
          </div>
          <footer style={{ height: 56, flexShrink: 0, display: 'flex', alignItems: 'center',
            justifyContent: 'space-between', padding: '0 20px', borderTop: '1px solid var(--color-border)',
            background: 'var(--color-surface)' }}>
            <button type="button" className="btn btn--ghost btn--sm" disabled={!previous}
              onClick={() => setCurrent(previous)}>
              ← Previous
            </button>
            <span style={{ fontSize: 13, color: 'var(--color-muted)' }}>
              {progress.quiz.done} / {progress.quiz.total} answered · {progress.tasks.done} / {progress.tasks.total} coding started
            </span>
            <button type="button" className="btn btn--ghost btn--sm" disabled={!next} onClick={() => setCurrent(next)}>
              Next →
            </button>
          </footer>
        </main>
      </div>
      {confirming && (
        <OASubmitDialog warning={submitWarning(progress)} busy={submitting} error={submitError}
          onConfirm={() => submit()} onCancel={() => setConfirming(false)} />
      )}
      {ticket}
    </div>
  )
}
