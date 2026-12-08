// Phase 1 online assessment (SOW-03 §4): quiz + coding, server-authoritative timer, autosave, run tests.
import '../lib/monaco.js'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Editor from '@monaco-editor/react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { client, errText } from '../lib/api.js'
import { LANG_LABEL, mmss } from '../lib/format.js'
import { createOnce } from '../lib/once.js'
import { MONACO_LANG } from '../lib/monaco.js'
import { useProctoring } from '../lib/proctor.js'
import { useRecorder } from '../lib/recorder.js'
import { Button, Modal, Pill, Spinner, useToast } from '../components/ui.jsx'
import { CandidateBar } from './CandidateEntry.jsx'

const Md = ({ children }) => <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{children || ''}</ReactMarkdown></div>

function RunResults({ res }) {
  if (!res) return <p className="small muted">Run the sample tests to check your solution. Hidden tests are used for grading.</p>
  if (res.error) return <div className="alert danger"><span>{res.error}</span></div>
  if (!res.compile?.ok) return (
    <div className="col gap-8">
      <Pill tone="danger">Compilation error</Pill>
      <pre className="test-out danger-text">{res.compile?.stderr || 'The code did not compile.'}</pre>
    </div>
  )
  return (
    <div className="col gap-8">
      <div className="row"><Pill tone={res.passed === res.total ? 'ok' : 'human'}>{res.passed} / {res.total} sample tests pass</Pill></div>
      {res.results.map((r, i) => (
        <details key={i} className={`test-result ${r.passed ? 'pass' : 'fail'}`} open={!r.passed && i === res.results.findIndex((x) => !x.passed)}>
          <summary><span className={r.passed ? 'ok-text' : 'danger-text'}>{r.passed ? '✓' : '✕'}</span> Test {i + 1}
            {r.timed_out && <span className="warn-text"> · time limit</span>}{r.time_ms != null && <span className="muted-2"> · {r.time_ms} ms</span>}</summary>
          <div className="test-grid">
            <span className="caps">Input</span><pre className="test-out">{r.stdin}</pre>
            <span className="caps">Expected</span><pre className="test-out">{r.expected}</pre>
            <span className="caps">Your output</span><pre className="test-out">{r.actual || ' '}</pre>
            {r.error && <><span className="caps">Errors</span><pre className="test-out danger-text">{r.error}</pre></>}
          </div>
        </details>
      ))}
    </div>
  )
}

export default function OATest({ sid, token, info, stream, onDone }) {
  const api = useMemo(() => client(token), [token])
  const toast = useToast()
  const [view, setView] = useState(null)
  const [err, setErr] = useState(null)
  const [cur, setCur] = useState(0)
  const [visited, setVisited] = useState(() => new Set([0]))
  const [answers, setAnswers] = useState({})
  const [drafts, setDrafts] = useState({}) // ref -> lang -> code
  const [langs, setLangs] = useState({}) // ref -> lang
  const [runs, setRuns] = useState({}) // ref -> result
  const [running, setRunning] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [now, setNow] = useState(Date.now())
  const [saveState, setSaveState] = useState('saved')
  const offset = useRef(0)
  const timers = useRef({})
  const warned = useRef({})
  const finished = useRef(false)
  const vref = useRef(null)

  const recState = useRecorder({ sid, token, stream, enabled: !!view && !view.submitted })
  useProctoring({ sid, token, enabled: !!view && !view.submitted && info.proctoring !== 'off', aiVision: info.ai_vision, videoEl: vref, profile: info.proctoring })
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream, view])

  const apply = useCallback((v) => {
    offset.current = new Date(v.server_now).getTime() - Date.now()
    setView(v)
    if (v.submitted && !finished.current) { finished.current = true; onDone() }
  }, [onDone])

  useEffect(() => {
    api.post(`/c/${sid}/oa/start`).then((v) => {
      apply(v)
      setAnswers(v.answers || {})
      setDrafts(v.drafts || {})
      setLangs(v.language || {})
    }).catch(setErr)
  }, [api, sid, apply])
  // Pick up HR extensions / a sweeper submit.
  useEffect(() => {
    if (!view) return
    const id = setInterval(() => api.get(`/c/${sid}/oa`).then(apply).catch(() => {}), 60_000)
    return () => clearInterval(id)
  }, [api, sid, view, apply])
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 500); return () => clearInterval(id) }, [])

  const items = useMemo(() => view?.started ? [...view.quiz.map((q) => ({ kind: 'quiz', ...q })), ...view.coding.map((t) => ({ kind: 'coding', ...t }))] : [], [view])
  const left = view?.deadline ? (new Date(view.deadline).getTime() - (now + offset.current)) / 1000 : null
  // The task the candidate has open, sent at every switch (#34): the risk brain places a paste on the task it was made in.
  const openRef = view && !view.submitted ? items[cur]?.ref : null
  useEffect(() => {
    if (!openRef) return
    const at = Date.now()
    api.post(`/c/${sid}/oa/focus`, { task_id: openRef, at, client_now: at }).catch(() => {}) // best effort: never blocks the test
  }, [api, sid, openRef])

  const fail = useCallback((e) => {
    if (e?.status === 409 && !finished.current) { finished.current = true; onDone() }
  }, [onDone])

  const flush = useCallback(async () => {
    const pending = Object.values(timers.current)
    timers.current = {}
    await Promise.all(pending.map(({ id, run }) => { clearTimeout(id); return run() }))
  }, [])

  // Single flight: the 500 ms clock re-fires the overdue submit and the button can be double-clicked, so one request
  // runs at a time; a failed attempt toasts once and re-opens the guard so the next tick (or click) retries.
  const once = useRef(createOnce())
  const submit = useCallback((auto) => {
    if (finished.current) return undefined
    return once.current.run(async () => {
      setSubmitting(true)
      try { await flush() } catch { /* best effort */ }
      try { await api.post(`/c/${sid}/oa/submit`) } catch (e) {
        if (e.status !== 409) { setSubmitting(false); toast(errText(e), true); once.current.reset(); return }
      }
      finished.current = true
      if (auto) toast('Time is up — your test was submitted.')
      onDone()
    })
  }, [api, sid, flush, onDone, toast])

  useEffect(() => {
    if (left == null || finished.current) return
    if (left <= 300 && left > 60 && !warned.current[5]) { warned.current[5] = true; toast('5 minutes left') }
    if (left <= 60 && left > 0 && !warned.current[1]) { warned.current[1] = true; toast('1 minute left — your test submits automatically at 00:00', true) }
    if (left <= 0) submit(true)
  }, [left, submit, toast])

  if (err) return <div className="full-center"><div className="alert danger"><span>{errText(err)}</span></div></div>
  if (!view) return <div className="full-center"><Spinner /></div>

  const item = items[cur]
  const go = (i) => { setCur(i); setVisited((s) => new Set(s).add(i)) }
  const langOf = (t) => langs[t.ref] || t.languages[0]
  const codeOf = (t, l = langOf(t)) => drafts[t.ref]?.[l] ?? t.starter_code?.[l] ?? ''
  const isAnswered = (it) => it.kind === 'quiz' ? answers[it.ref] != null : drafts[it.ref] && Object.entries(drafts[it.ref]).some(([l, c]) => c.trim() && c !== (it.starter_code?.[l] ?? ''))
  const unanswered = items.filter((it) => !isAnswered(it)).length
  const quizN = view.quiz.length

  const choose = (ref, i) => {
    setAnswers((a) => ({ ...a, [ref]: i }))
    api.put(`/c/${sid}/oa/answers`, { ref, answer: i }).catch((e) => { fail(e); toast(`Answer not saved: ${errText(e)}`, true) })
  }
  const edit = (t, l, code) => {
    setDrafts((d) => ({ ...d, [t.ref]: { ...(d[t.ref] || {}), [l]: code } }))
    const key = `${t.ref}:${l}`
    clearTimeout(timers.current[key]?.id)
    setSaveState('saving')
    const run = () => api.put(`/c/${sid}/oa/code`, { ref: t.ref, language: l, code })
      .then(() => setSaveState('saved')).catch((e) => { setSaveState('error'); fail(e) })
    timers.current[key] = { id: setTimeout(() => { delete timers.current[key]; run() }, 800), run }
  }
  const switchLang = (t, l) => {
    setLangs((x) => ({ ...x, [t.ref]: l }))
    api.put(`/c/${sid}/oa/code`, { ref: t.ref, language: l, code: codeOf(t, l) }).catch(fail)
  }
  const runTests = async (t) => {
    setRunning(true)
    const l = langOf(t)
    try {
      setRuns((r) => ({ ...r, [t.ref]: null }))
      const res = await api.post(`/c/${sid}/oa/run`, { ref: t.ref, language: l, code: codeOf(t, l) })
      setRuns((r) => ({ ...r, [t.ref]: res }))
    } catch (e) {
      fail(e)
      setRuns((r) => ({ ...r, [t.ref]: { error: e.status === 429 ? 'Too many runs — you can run the tests 10 times per minute. Wait a moment and try again.' : errText(e) } }))
    } finally { setRunning(false) }
  }

  return (
    <div className="app">
      <CandidateBar title={`Online assessment · ${info.candidate_name}`}>
        {recState === 'recording' && <span className="rec"><i className="dot" />REC</span>}
        {info.proctoring !== 'off' && <Pill tone="dim" title="Proctoring is on">proctored</Pill>}
        <span className={`small ${saveState === 'error' ? 'danger-text' : 'muted-2'}`} aria-live="polite">{saveState === 'saving' ? 'saving…' : saveState === 'error' ? 'not saved' : 'all changes saved'}</span>
        <span className={`timer ${left <= 60 ? 'crit' : left <= 300 ? 'warn' : ''}`} role="timer" aria-label="Time left">{mmss(left)}</span>
        <Button variant="primary" onClick={() => setConfirm(true)} loading={submitting}>Submit test</Button>
      </CandidateBar>
      <div className="oa">
        <nav className="oa-nav" aria-label="Questions">
          {quizN > 0 && <div className="caps nav-caps">Quiz</div>}
          {items.map((it, i) => (
            <div key={it.ref} className="contents">
              {i === quizN && <div className="caps nav-caps">Coding</div>}
              <button className={i === cur ? 'on' : ''} onClick={() => go(i)} aria-current={i === cur ? 'step' : undefined}>
                <span className={`st ${isAnswered(it) ? 'ans' : visited.has(i) ? 'vis' : ''}`} />
                <span className="label-mono-sm muted">{it.kind === 'quiz' ? `Q${i + 1}` : `T${i - quizN + 1}`}</span>
                <span className="nav-title">{it.kind === 'quiz' ? (it.topic || 'Question') : it.title}</span>
              </button>
            </div>
          ))}
          <div className="spacer" />
          <div className="self-view"><video ref={vref} autoPlay muted playsInline className="mirror" /></div>
          <p className="small muted-2 center mt-8">{items.length - unanswered} / {items.length} answered</p>
        </nav>
        <main className="oa-main">
          {item?.kind === 'quiz' && (
            <div className="quiz">
              <div className="row mb-16">
                <span className="caps">Q{cur + 1} / {quizN}</span>
                {item.topic && <Pill>{item.topic}</Pill>}{item.difficulty && <Pill tone="dim">{item.difficulty}</Pill>}
              </div>
              <Md>{item.question}</Md>
              <div className="col gap-8 mt-16" role="radiogroup" aria-label="Options">
                {item.options.map((o, i) => (
                  <div key={i} role="radio" tabIndex={0} aria-checked={answers[item.ref] === i}
                    className={`option ${answers[item.ref] === i ? 'on' : ''}`}
                    onClick={() => choose(item.ref, i)} onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); choose(item.ref, i) } }}>
                    <span className="radio" /><span className="grow"><span className="label-mono-sm muted">{String.fromCharCode(65 + i)}.</span> {o}</span>
                  </div>
                ))}
              </div>
              <div className="row mt-24">
                <Button disabled={cur === 0} onClick={() => go(cur - 1)}>← Previous</Button>
                <span className="spacer" />
                {cur < items.length - 1 && <Button onClick={() => go(cur + 1)}>Next →</Button>}
              </div>
            </div>
          )}
          {item?.kind === 'coding' && (
            <div className="code-split">
              <section className="card statement">
                <div className="row mb-8">
                  <span className="caps">T{cur - quizN + 1}</span>
                  {item.difficulty && <Pill tone="dim">{item.difficulty}</Pill>}
                </div>
                <h2 className="mb-16">{item.title}</h2>
                <Md>{item.statement}</Md>
                {item.samples?.length > 0 && <>
                  <div className="caps mt-16 mb-8">Examples</div>
                  {item.samples.map((s, i) => (
                    <div key={i} className="sample">
                      <div><span className="caps">Input</span><pre className="test-out">{s.stdin}</pre></div>
                      <div><span className="caps">Output</span><pre className="test-out">{s.stdout}</pre></div>
                    </div>
                  ))}
                </>}
              </section>
              <section className="col gap-16">
                <div className="editor-shell" data-proctor-allow>
                  <div className="editor-bar">
                    <span className="caps">Solution</span>
                    <span className="spacer" />
                    <select className="select np-lang" value={langOf(item)} onChange={(e) => switchLang(item, e.target.value)} aria-label="Language">
                      {item.languages.map((l) => <option key={l} value={l}>{LANG_LABEL[l] || l}</option>)}
                    </select>
                    <Button size="sm" variant="primary" onClick={() => runTests(item)} loading={running}>Run tests</Button>
                  </div>
                  <Editor
                    height="calc(100vh - 380px)"
                    theme="vx-dark"
                    path={`${item.ref}/${langOf(item)}`}
                    language={MONACO_LANG[langOf(item)] || langOf(item)}
                    defaultValue={codeOf(item)}
                    onChange={(v) => edit(item, langOf(item), v ?? '')}
                    options={{ minimap: { enabled: false }, fontSize: 13, fontFamily: 'JetBrains Mono, monospace', scrollBeyondLastLine: false, automaticLayout: true, tabSize: 4 }}
                  />
                </div>
                <div className="card tight results"><RunResults res={runs[item.ref]} /></div>
              </section>
            </div>
          )}
        </main>
      </div>
      {confirm && (
        <Modal title="Submit your test?" caps="Final step" onClose={() => setConfirm(false)}
          footer={<><Button onClick={() => setConfirm(false)}>Keep working</Button><Button variant="primary" loading={submitting} onClick={() => submit(false)}>Submit test</Button></>}>
          {unanswered > 0
            ? <div className="alert warn"><span><b>{unanswered}</b> of {items.length} items are not answered yet.</span></div>
            : <div className="alert ok"><span>All {items.length} items are answered.</span></div>}
          <p className="muted mt-16">After submitting you cannot change your answers. The language selected for each coding task is the one graded. Time left: <span className="mono">{mmss(left)}</span>.</p>
        </Modal>
      )}
    </div>
  )
}
