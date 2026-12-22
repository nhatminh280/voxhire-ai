// Candidate phase link: /interview/:sid?t=<jwt> → lobby (window, devices, consent) → the phase.
import '../rooms.css'
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, client, errText, scopedToken } from '../lib/api.js'
import { candidateDevice, onRefused, pickToken } from '../lib/entryCode.js'
import { fmtTime } from '../lib/format.js'
import { getCamMic, isPhone, mediaErrorText, useMicLevel } from '../lib/media.js'
import { screenCheckable } from '../lib/integrity.js'
import { Button, Card, Logo, Pill, Spinner } from '../components/ui.jsx'
import VerifyGate from '../components/VerifyGate.jsx'
import { CandidateLangToggle, useCaseLang, useT } from '../i18n/I18nProvider.jsx'

const OATest = lazy(() => import('./OATest.jsx'))
const ScreeningAI = lazy(() => import('./ScreeningAI.jsx'))
const ScreeningVoice = lazy(() => import('./ScreeningVoice.jsx'))
const CallRoom = lazy(() => import('./CallRoom.jsx'))

// The mailed link itself (for the address bar), and the token to call the API with: this browser's own one after its code.
export function useCandidateLink(sid) {
  const [params] = useSearchParams()
  const store = scopedToken('cand', sid)
  const t = params.get('t')
  if (t && store.get() !== t) store.set(t)
  return t || store.get()
}
export const useCandidateToken = (sid) => pickToken(useCandidateLink(sid), candidateDevice(sid).get())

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
  const { sid } = useParams()
  return (
    <header className="topbar">
      <Logo />
      <span className="muted-2">/</span>
      <span className="label-mono muted">{title}</span>
      <div className="spacer" />
      {children}
      <CandidateLangToggle sid={sid} />
    </header>
  )
}

function Countdown({ to, onDone }) {
  const { t } = useT()
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id) }, [])
  const left = Math.max(0, new Date(to).getTime() - now)
  useEffect(() => { if (left === 0) onDone?.() }, [left === 0]) // eslint-disable-line react-hooks/exhaustive-deps
  const d = Math.floor(left / 86400e3), h = Math.floor(left / 3600e3) % 24, m = Math.floor(left / 60e3) % 60, s = Math.floor(left / 1e3) % 60
  const pad = (x) => String(x).padStart(2, '0')
  return <span className="countdown" role="timer">{d > 0 && `${t('candidate.daysShort', { n: d })} `}{pad(h)}:{pad(m)}:{pad(s)}</span>
}

function DeviceCheck({ stream, setStream }) {
  const { t } = useT()
  const vref = useRef(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const level = useMicLevel(stream)
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream])
  const turnOn = async () => {
    setBusy(true); setErr(null)
    try { setStream(await getCamMic()) } catch (e) { setErr(mediaErrorText(e, t)) } finally { setBusy(false) }
  }
  const cam = stream?.getVideoTracks()[0]
  return (
    <Card caps={t('candidate.device.step')} title={t('candidate.device.title')}>
      <div className="preview">
        {stream ? <video ref={vref} autoPlay muted playsInline className="mirror" /> : (
          <div className="preview-empty">
            <span className="muted small">{t('candidate.device.needed')}</span>
            <Button variant="primary" onClick={turnOn} loading={busy}>{t('candidate.device.turnOn')}</Button>
          </div>
        )}
        {stream && <span className="preview-tag"><i className="dot live" />{cam?.label?.slice(0, 40) || t('candidate.device.cameraFallback')}</span>}
      </div>
      {err && <div className="alert danger mt-16"><span>{err}</span><Button size="sm" className="right" onClick={turnOn}>{t('common.retry')}</Button></div>}
      {stream && (
        <div className="row mt-16 wrap">
          <span className="caps">{t('candidate.device.micLevel')}</span>
          <span className="meter wide" aria-label={t('candidate.device.micLevelAria')}><i style={{ width: `${Math.round(level * 100)}%` }} /></span>
          <span className={`small ${level > 0.08 ? 'ok-text' : 'muted'}`}>{level > 0.08 ? t('candidate.device.heard') : t('candidate.device.sayTest')}</span>
        </div>
      )}
    </Card>
  )
}

function ConsentText({ info }) {
  const { t } = useT()
  const proctored = info.proctoring !== 'off'
  const recorded = info.type === 'oa' ? 'candidate.consent.recordedOa' : 'candidate.consent.recordedLive'
  return (
    <div className="consent-text small">
      <p><b>{t('candidate.consent.recordedHead')}</b> {t(recorded, { days: info.retention_days })}</p>
      {proctored && <>
        <p><b>{t('candidate.consent.checkedHead')}</b> {t('candidate.consent.checkedBody')}</p>
        <p>{t('candidate.consent.checkedReview')}</p>
      </>}
      <p><b>{t('candidate.consent.processedHead')}</b> {t('candidate.consent.processedBody')}</p>
    </div>
  )
}

function Lobby({ sid, token, link, info, reload, onStart, stream, setStream }) {
  const { t, lang } = useT()
  const [agree, setAgree] = useState(info.consented)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const phone = isPhone()
  const w = info.window
  const resume = info.status === 'in_progress'
  const open = w.open || resume
  const title = t(`phase.${info.type}`)
  const proctored = info.proctoring !== 'off'
  // a proctored phase needs the second-screen check (Chrome / Edge on a computer): checked by feature, not by name
  const noScreenCheck = proctored && !phone && !screenCheckable()
  const min = info.duration_min
  const rules = {
    oa: [t('candidate.rules.oa1', { min }), t('candidate.rules.oa2'), t('candidate.rules.oa3')],
    screening: info.mode === 'ai_led' && info.voice
      ? [t('candidate.rules.voice1'), t('candidate.rules.voice2'), t('candidate.rules.voice3', { min })]
      : info.mode === 'ai_led'
      ? [t('candidate.rules.ai1'), t('candidate.rules.ai2'), t('candidate.rules.ai3')]
      : [t('candidate.rules.human1'), t('candidate.rules.human2'), t('candidate.rules.human3', { min })],
    interview: [t('candidate.rules.interview1'), t('candidate.rules.interview2'), t('candidate.rules.interview3')],
  }[info.type]

  const start = async () => {
    setBusy(true); setErr(null)
    try {
      if (!info.consented) await client(token).post(`/c/${sid}/consent`, { accepted: true, proctoring: info.proctoring }) // what this screen said
      onStart()
    } catch (e) { setErr(errText(e, t)) } finally { setBusy(false) }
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
        {phone && <div className="alert warn mb-16"><span>{t('candidate.lobby.phoneWarn')}</span></div>}
        {noScreenCheck && <div className="alert warn mb-16"><span>{t('candidate.lobby.noScreenCheck')}</span></div>}
        <div className="lobby">
          <div className="col gap-16">
            <DeviceCheck stream={stream} setStream={setStream} />
            <Card caps={t('candidate.consent.step')} title={t('candidate.consent.title')}>
              <ConsentText info={info} />
              <label className="check mt-16">
                <input type="checkbox" checked={agree} disabled={info.consented} onChange={(e) => setAgree(e.target.checked)} />
                <span>{t(proctored ? 'candidate.consent.agreeChecks' : 'candidate.consent.agree')}</span>
              </label>
            </Card>
          </div>
          <div className="col gap-16">
            <Card caps={t('candidate.lobby.when')}>
              <div className="kv">
                <span>{t('candidate.lobby.scheduled')}</span><span className="mono">{fmtTime(w.scheduled_at, lang)}</span>
                <span>{t('candidate.lobby.duration')}</span><span className="mono">{t('candidate.lobby.minutes', { n: min })}</span>
                <span>{t('candidate.lobby.opens')}</span><span className="mono">{fmtTime(w.opens_at, lang)}</span>
              </div>
              {!open && !w.closed && w.opens_at && (
                <div className="cradle mt-16 center col gap-4">
                  <span className="caps">{t('candidate.lobby.opensIn')}</span>
                  <Countdown to={w.opens_at} onDone={reload} />
                  <span className="small muted">{t('candidate.lobby.joinEarly')}</span>
                </div>
              )}
              {w.closed && !resume && <div className="alert danger mt-16"><span>{t('candidate.lobby.windowClosed')}</span></div>}
              {info.can_reschedule && (
                <Link className="small mt-16" style={{ display: 'inline-block' }} to={`/interview/${sid}/reschedule?t=${encodeURIComponent(link)}`}>{t('candidate.lobby.cantMake')}</Link>
              )}
            </Card>
            <Card caps={t('candidate.lobby.before')}>
              <ul className="rules">{(proctored ? [...rules, t('candidate.rules.proctored')] : rules).map((r) => <li key={r}>{r}</li>)}</ul>
              {proctored && <p className="small muted mt-8">{t('candidate.lobby.calibrate')}</p>}
            </Card>
            {err && <div className="alert danger"><span>{err}</span></div>}
            <Button variant="primary" size="lg" onClick={start} loading={busy}
              disabled={phone || noScreenCheck || !open || !stream || !agree || (w.closed && !resume)}>
              {t(resume ? 'candidate.lobby.resume' : 'candidate.lobby.start', { phase: title.toLowerCase() })}
            </Button>
            {!stream && <span className="small muted-2 center">{t('candidate.lobby.turnOnHint')}</span>}
          </div>
        </div>
      </main>
    </div>
  )
}

export default function CandidateEntry() {
  const { sid } = useParams()
  const { t } = useT()
  const link = useCandidateLink(sid)
  const [device, setDevice] = useState(() => candidateDevice(sid).get())
  const token = pickToken(link, device)
  const [info, setInfo] = useState(null)
  const [err, setErr] = useState(null)
  const [stage, setStage] = useState('lobby') // lobby | run | thanks
  const [stream, setStream] = useState(null)
  // before `info` arrives (a 410 / 401 / 404 page) this is the browser language; then the case language, unless the candidate picked one
  useCaseLang(info?.language, sid)

  const load = useCallback(async () => {
    try { setInfo(await client(token).get(`/c/${sid}`)); setErr(null) } catch (e) { setErr(e) }
  }, [sid, token])
  useEffect(() => { if (token) load() }, [load, token])
  // Back to the lobby with a fresh camera: `tok` = this browser's new token, null = ask for a code.
  const takeDevice = useCallback((tok) => { candidateDevice(sid).set(tok); setStream(null); setInfo(null); setErr(null); setStage('lobby'); setDevice(tok) }, [sid])
  useEffect(() => onRefused(token, (why) => {
    const stored = candidateDevice(sid).get()
    if (stored && stored !== device && pickToken(link, stored) !== token) takeDevice(stored) // another tab typed the code
    else if (why === 'device_replaced') { setStream(null); setErr(new ApiError(409, why)) }
    else { setStream(null); setStage('lobby'); if (stage !== 'lobby') load() }
  }), [token, device, link, sid, stage, load, takeDevice])
  useEffect(() => () => stream?.getTracks().forEach((tr) => tr.stop()), [stream])
  // Re-check the window every 30 s while waiting in the lobby.
  useEffect(() => {
    if (stage !== 'lobby' || !info?.window || info.window.open) return
    const id = setInterval(load, 30_000)
    return () => clearInterval(id)
  }, [stage, info, load])

  const done = useCallback(() => { setStage('thanks'); stream?.getTracks().forEach((tr) => tr.stop()) }, [stream])

  if (!token) return <StatusPage tone="danger" icon="!" title={t('candidate.incomplete.title')}>{t('candidate.incomplete.body')}</StatusPage>
  if (err) {
    if (err.detail === 'device_replaced') {
      return <StatusPage tone="warn" icon="⇄" title={t('verify.replacedTitle')} actions={<Button onClick={() => takeDevice(null)}>{t('verify.useThis')}</Button>}>{t('verify.replacedBody')}</StatusPage>
    }
    if (err.status === 410) return <StatusPage tone="warn" icon="↻" title={t('candidate.replaced.title')}>{t('candidate.replaced.body')}</StatusPage>
    if (err.status === 401 || err.status === 403) return <StatusPage tone="danger" icon="!" title={t('candidate.invalid.title')}>{t('candidate.invalid.body')}</StatusPage>
    if (err.status === 404) return <StatusPage tone="danger" icon="?" title={t('candidate.notFound.title')}>{t('candidate.notFound.body')}</StatusPage>
    return <StatusPage tone="danger" icon="!" title={t('candidate.wentWrong')} actions={<Button onClick={load}>{t('common.tryAgain')}</Button>}>{errText(err, t)}</StatusPage>
  }
  if (!info) return <div className="full-center"><Spinner /></div>
  if (stage === 'thanks' || ['evaluating', 'done'].includes(info.status)) {
    return <StatusPage title={t('candidate.thanks.title')}>{t('candidate.thanks.body')}</StatusPage>
  }
  if (info.case_completed) return <StatusPage tone="dim" icon="■" title={t('candidate.closed.title')}>{t('candidate.closed.body')}</StatusPage>
  if (info.status === 'canceled') return <StatusPage tone="warn" icon="✕" title={t('candidate.canceled.title')}>{t('candidate.canceled.body')}</StatusPage>
  if (info.status === 'skipped') return <StatusPage tone="dim" icon="→" title={t('candidate.skipped.title')}>{t('candidate.skipped.body')}</StatusPage>
  if (info.state === 'expired') return <StatusPage tone="warn" icon="⏱" title={t('candidate.expired.title')}>{t('candidate.expired.body')}</StatusPage>

  if (info.verify_required) {
    const api = client(link)
    return <VerifyGate email={info.email} company={info.company} send={() => api.post(`/c/${sid}/verify/send`)}
      check={async (code) => takeDevice((await api.post(`/c/${sid}/verify/check`, { code })).token)} />
  }

  if (stage === 'lobby') return <Lobby sid={sid} token={token} link={link || token} info={info} reload={load} onStart={() => { setInfo({ ...info, consented: true }); setStage('run') }} stream={stream} setStream={setStream} />

  const props = { sid, token, info, stream, onDone: done }
  return (
    <Suspense fallback={<div className="full-center"><Spinner /></div>}>
      {info.type === 'oa' ? <OATest {...props} /> : info.type === 'screening' && info.mode === 'ai_led' ? (info.voice ? <ScreeningVoice {...props} /> : <ScreeningAI {...props} />) : <CallRoom {...props} />}
    </Suspense>
  )
}
