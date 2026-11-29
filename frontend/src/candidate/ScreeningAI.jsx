// Phase 2 AI mode (SOW-05 §3), run in the browser: speechSynthesis speaks the script, Web Speech
// recognises the answers, the server owns the follow-up budget. Recorded; proctored like OA / Phase 3 when the backend
// says so (info.proctoring, #29).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { client, errText } from '../lib/api.js'
import { mmss } from '../lib/format.js'
import { speechLang, useMicLevel } from '../lib/media.js'
import { proctoringOn } from '../lib/phase.js'
import { useProctoring } from '../lib/proctor.js'
import { useRecorder } from '../lib/recorder.js'
import { createRecognizer, speechSupported } from '../lib/speech.js'
import { Button, Pill, Spinner } from '../components/ui.jsx'
import { CandidateBar } from './CandidateEntry.jsx'

const SILENCE_MS = 20_000
const STILL_THERE = {
  en: 'Are you still there? Take your time, and press Done when you finish.',
  vi: 'Bạn còn ở đó không? Cứ từ từ nhé, trả lời xong thì bấm Xong.',
}
const UI = {
  en: { done: 'Done', repeat: 'Repeat question', skip: 'Skip', listening: 'Listening…', speaking: 'Speaking…', type: 'Type your answer' },
  vi: { done: 'Xong', repeat: 'Đọc lại câu hỏi', skip: 'Bỏ qua', listening: 'Đang nghe…', speaking: 'Đang nói…', type: 'Nhập câu trả lời' },
}

function speak(text, lang) {
  return new Promise((resolve) => {
    const ss = window.speechSynthesis
    if (!ss || !text) return resolve()
    ss.cancel()
    const u = new SpeechSynthesisUtterance(text)
    const tag = speechLang(lang)
    u.lang = tag
    const voices = ss.getVoices()
    u.voice = voices.find((v) => v.lang === tag) || voices.find((v) => v.lang?.startsWith(lang)) || null
    u.rate = 1
    let done = false
    const finish = () => { if (!done) { done = true; clearTimeout(guard); resolve() } }
    const guard = setTimeout(finish, 4000 + text.length * 110) // some engines never fire onend
    u.onend = finish
    u.onerror = finish
    ss.speak(u)
  })
}

export default function ScreeningAI({ sid, token, info, stream, onDone }) {
  const api = useMemo(() => client(token), [token])
  const [script, setScript] = useState(null)
  const [err, setErr] = useState(null)
  const [started, setStarted] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [caption, setCaption] = useState('') // what the assistant says
  const [question, setQuestion] = useState(null) // { label, text }
  const [listening, setListening] = useState(false)
  const [finalText, setFinalText] = useState('')
  const [interim, setInterim] = useState('')
  const [typed, setTyped] = useState('')
  const [progress, setProgress] = useState({ i: 0, n: 0 })
  const [now, setNow] = useState(Date.now())
  const ctl = useRef({}) // capture controls
  const alive = useRef(true)
  const level = useMicLevel(stream)
  const recState = useRecorder({ sid, token, stream, enabled: started })
  const vref = useRef(null) // the detectors' hidden camera view (#29); the mic is untouched
  const proctored = proctoringOn(info)
  useProctoring({ sid, token, enabled: started && proctored, aiVision: info.ai_vision, videoEl: vref, profile: info.proctoring })
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream, script])
  const lang = script?.language || info.language || 'en'
  const ui = UI[lang] || UI.en

  useEffect(() => { alive.current = true; return () => { alive.current = false; window.speechSynthesis?.cancel(); ctl.current.rec?.abort() } }, [])
  useEffect(() => { api.post(`/c/${sid}/screening/start`).then(setScript).catch(setErr) }, [api, sid])
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id) }, [])
  useEffect(() => { window.speechSynthesis?.getVoices() }, [])

  const say = useCallback(async (text) => {
    if (!alive.current) return
    setCaption(text)
    setSpeaking(true)
    await speak(text, lang)
    setSpeaking(false)
  }, [lang])

  /** Listen until Done / Skip / timeout. → {text, started_at, ended_at, skipped, timed_out} */
  const capture = useCallback((speakIt) => new Promise((resolve) => {
    const startedAt = new Date().toISOString()
    let text = ''
    let lastSpeech = Date.now()
    let prompted = false
    let paused = false
    setFinalText(''); setInterim(''); setTyped('')
    const rec = createRecognizer({
      lang: speechLang(lang),
      onSpeech: () => { lastSpeech = Date.now(); prompted = false },
      onInterim: (t) => setInterim(t),
      onFinal: (t) => { text = `${text} ${t}`.trim(); setFinalText(text) },
    })
    const pause = async (fn) => { paused = true; rec?.stop(); setListening(false); await fn(); lastSpeech = Date.now(); paused = false; if (!ended) { rec?.start(); setListening(true) } }
    let ended = false
    const end = (how) => {
      if (ended) return
      ended = true
      clearInterval(tick)
      rec?.abort()
      setListening(false)
      setInterim('')
      const typedNow = ctl.current.typed?.() || ''
      resolve({ text: (text || typedNow).trim(), started_at: startedAt, ended_at: new Date().toISOString(), skipped: how === 'skip', timed_out: how === 'timeout' })
    }
    const tick = setInterval(() => {
      if (paused || !rec) return // the typed fallback has no silence rule
      if (Date.now() - lastSpeech < SILENCE_MS) return
      if (!prompted) { prompted = true; pause(() => say(ctl.current.stillThere || STILL_THERE[lang] || STILL_THERE.en)) } else end('timeout')
    }, 500)
    ctl.current = { ...ctl.current, rec, end, repeat: () => pause(speakIt) }
    rec?.start()
    setListening(true)
  }), [lang, say])

  // Space = Done (not while typing in the fallback textarea).
  useEffect(() => {
    const k = (e) => {
      if (e.code !== 'Space' || !listening || e.target.closest?.('textarea, input, button, select')) return
      e.preventDefault()
      ctl.current.end?.('done')
    }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [listening])
  ctl.current.typed = () => typed

  const run = async () => {
    setStarted(true)
    const s = script
    const L = s.lines
    ctl.current.stillThere = L.still_there
    try {
      await say(L.greeting)
      await say(L.format)
      // mic check: first recognised speech or 10 s
      await say(L.mic_check)
      setQuestion(null)
      await new Promise((resolve) => {
        const rec = createRecognizer({ lang: speechLang(lang), onSpeech: () => { rec.abort(); clearTimeout(t); setListening(false); resolve() } })
        const t = setTimeout(() => { rec?.abort(); setListening(false); resolve() }, 10_000)
        if (rec) { rec.start(); setListening(true) } else { clearTimeout(t); setTimeout(resolve, 1500) }
      })
      const todo = s.questions.filter((q) => !s.answered.includes(q.id))
      const n = s.questions.length
      for (const q of todo) {
        if (!alive.current) return
        const idx = s.questions.indexOf(q) + 1
        setProgress({ i: idx, n })
        setQuestion({ label: `Question ${idx} / ${n}`, text: q.text })
        const ask = () => say(q.text)
        await ask()
        const a = await capture(ask)
        setQuestion({ label: `Question ${idx} / ${n}`, text: q.text, saving: true })
        const r = await api.post(`/c/${sid}/screening/answer`, { question_id: q.id, ...a })
        if (r.followup) {
          setQuestion({ label: `Question ${idx} · follow-up`, text: r.followup })
          await say(L.followup_bridge)
          const askF = () => say(r.followup)
          await askF()
          const f = await capture(askF)
          await api.post(`/c/${sid}/screening/answer`, { question_id: `${q.id}#f1`, ...f })
        }
      }
      setQuestion(null)
      await say(L.closing)
      await api.post(`/c/${sid}/screening/end`).catch((e) => { if (e.status !== 409) throw e })
      onDone()
    } catch (e) {
      if (e?.status === 409) { onDone(); return }
      setErr(e)
    }
  }

  if (err) return <div className="full-center"><div className="alert danger"><span>{errText(err)}</span>{script && <Button size="sm" onClick={() => location.reload()}>Reload</Button>}</div></div>
  if (!script) return <div className="full-center"><Spinner /></div>
  const endsIn = script.ends_at ? (new Date(script.ends_at).getTime() - now) / 1000 : null

  return (
    <div className="app">
      <CandidateBar title={`Screening · ${info.candidate_name}`}>
        {recState === 'recording' && <span className="rec"><i className="dot" />REC</span>}
        {proctored && <Pill tone="dim" title="Proctoring is on">proctored</Pill>}
        {progress.n > 0 && <Pill tone="ai">{progress.i} / {progress.n}</Pill>}
        {endsIn != null && <span className="timer" title="Planned time left (advisory)">{mmss(endsIn)}</span>}
      </CandidateBar>
      <main className="page page-narrow screening">
        {!started ? (
          <div className="card raised center col gap-16 screening-start">
            <div className="speaking-orb"><span className="orb-core" /></div>
            <h2>Ready when you are</h2>
            <p className="muted" style={{ maxWidth: 520, textAlign: 'center' }}>
              The assistant will greet you, then ask {script.questions.length} questions out loud. Answer by speaking; press <span className="kbd">Space</span> or <b>{ui.done}</b> when you finish each answer.
              {script.answered.length > 0 && ` You already answered ${script.answered.length} — we continue where you left off.`}
            </p>
            {!speechSupported && <div className="alert warn"><span>Speech recognition is not available in this browser, so you will type your answers. Chrome or Edge can recognise speech.</span></div>}
            <Button variant="primary" size="lg" onClick={run} autoFocus>Start the screening</Button>
          </div>
        ) : (
          <div className="col gap-24">
            <div className="center col gap-16">
              <div className={`speaking-orb ${speaking ? 'on' : ''} ${listening ? 'listen' : ''}`} style={listening ? { '--lvl': level } : undefined}>
                <span className="orb-core" />
              </div>
              <span className="caps">{speaking ? ui.speaking : listening ? ui.listening : ' '}</span>
              <p className="assistant-line" aria-live="polite">{caption}</p>
            </div>
            {question && (
              <section className="card raised">
                <div className="caps mb-8">{question.label}</div>
                <h2 className="question-text">{question.text}</h2>
                {(listening || question.saving) && (
                  <>
                    {speechSupported ? (
                      <div className="transcript-box mt-16" aria-live="polite">
                        {finalText}{interim && <span className="muted"> {interim}</span>}
                        {!finalText && !interim && <span className="muted-2">Your answer appears here as you speak…</span>}
                      </div>
                    ) : (
                      <textarea className="textarea mt-16" rows={5} placeholder={ui.type} value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus />
                    )}
                    <div className="row mt-16 wrap">
                      <Button variant="primary" onClick={() => ctl.current.end?.('done')} disabled={!listening}>{ui.done} <span className="kbd">Space</span></Button>
                      <Button onClick={() => ctl.current.repeat?.()} disabled={!listening}>{ui.repeat}</Button>
                      <span className="spacer" />
                      <Button variant="ghost" onClick={() => ctl.current.end?.('skip')} disabled={!listening}>{ui.skip}</Button>
                      {question.saving && <Spinner />}
                    </div>
                  </>
                )}
              </section>
            )}
            {!question && listening && (
              <div className="row center gap-8"><span className="caps">Mic</span><span className="meter wide"><i style={{ width: `${Math.round(level * 100)}%` }} /></span></div>
            )}
          </div>
        )}
        <video ref={vref} autoPlay muted playsInline className="probe-video" aria-hidden="true" />
      </main>
    </div>
  )
}
