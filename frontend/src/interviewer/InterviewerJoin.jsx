// /join/:sid?i=<invite token> (or HR without `i`, optionally hidden) → name → InterviewerRoom.
import '../rooms.css'
import { lazy, Suspense, useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { client, errText, hrToken, scopedToken } from '../lib/api.js'
import { interviewerDevice, onRefused } from '../lib/entryCode.js'
import { fmtTime } from '../lib/format.js'
import { Button, Card, Field, Logo, Pill, Spinner, Switch } from '../components/ui.jsx'
import VerifyGate from '../components/VerifyGate.jsx'
import { LangToggle, useT } from '../i18n/I18nProvider.jsx'
import { StatusPage } from '../candidate/CandidateEntry.jsx'

const InterviewerRoom = lazy(() => import('./InterviewerRoom.jsx'))
const nameStore = {
  get: () => { try { return localStorage.getItem('vx_iv_name') || '' } catch { return '' } },
  set: (v) => { try { localStorage.setItem('vx_iv_name', v) } catch { /* ignore */ } },
}

// The interviewer pages sit outside the HR shell, so the VI/EN button floats in the corner.
const LangCorner = () => <div style={{ position: 'fixed', top: 12, right: 12, zIndex: 20 }}><LangToggle /></div>

export default function InterviewerJoin() {
  const { t, lang } = useT()
  const { sid } = useParams()
  const [params] = useSearchParams()
  const invite = params.get('i')
  const store = scopedToken('iv', sid)
  const hrTok = hrToken.get()
  const devStore = interviewerDevice(sid)
  const [device, setDevice] = useState(() => devStore.get())
  const [token, setToken] = useState(() => store.get() || null)
  const [replaced, setReplaced] = useState(false)
  const [preview, setPreview] = useState(null)
  const [err, setErr] = useState(null)
  const [name, setName] = useState(nameStore.get())
  const [hidden, setHidden] = useState(true)
  const [busy, setBusy] = useState(false)
  const [joinErr, setJoinErr] = useState(null)

  useEffect(() => {
    if (token || !invite) return
    client(null).post(`/room/${sid}/invite-info`, { invite_token: invite, device }).then((p) => {
      setPreview(p)
      if (!nameStore.get() && p.last_name) setName(p.last_name)
    }).catch(setErr)
  }, [sid, invite, token, device])
  useEffect(() => onRefused(token, (why) => {
    const stored = interviewerDevice(sid).get()
    scopedToken('iv', sid).set(''); setPreview(null); setToken(null)
    if (stored && stored !== device) setDevice(stored) // another tab typed the code
    else setReplaced(why === 'device_replaced')
  }), [sid, token, device])

  const join = async (e) => {
    e.preventDefault()
    setBusy(true); setJoinErr(null)
    try {
      const body = invite ? { name: name.trim(), invite_token: invite, device } : { name: name.trim(), hidden }
      const r = await client(invite ? null : hrTok).post(`/room/${sid}/join`, body)
      nameStore.set(name.trim())
      store.set(r.token)
      setToken(r.token)
    } catch (e) {
      if (e.detail === 'verify_required') setPreview({ verify_required: true, email: preview.email })
      else if (e.status === 409 && e.detail === 'room_full') setErr(e)
      else if ([403, 410].includes(e.status) || String(e.detail).startsWith('phase_')) setErr(e)
      else setJoinErr(errText(e, t))
    } finally { setBusy(false) }
  }
  const leave = () => { store.set(''); setToken(null) }

  if (token) {
    return <Suspense fallback={<div className="full-center"><Spinner /></div>}><InterviewerRoom sid={sid} token={token} onInvalid={leave} /></Suspense>
  }
  const status = (page) => <><LangCorner />{page}</>
  if (err) {
    const d = err.detail
    if (d === 'room_full') return status(<StatusPage tone="warn" icon="■" title={t('interviewer.join.roomFullTitle')}>{t('interviewer.join.roomFullBody')}</StatusPage>)
    if (d === 'link_revoked') return status(<StatusPage tone="danger" icon="✕" title={t('interviewer.join.revokedTitle')}>{t('interviewer.join.revokedBody')}</StatusPage>)
    if (err.status === 410) return status(<StatusPage tone="warn" icon="⏱" title={t('interviewer.join.expiredTitle')}>{t('interviewer.join.expiredBody')}</StatusPage>)
    if (String(d).startsWith('phase_')) return status(<StatusPage tone="dim" icon="■" title={t('interviewer.join.endedTitle')}>{t('interviewer.join.endedBody')}</StatusPage>)
    if (err.status === 403 || err.status === 401) return status(<StatusPage tone="danger" icon="!" title={t('interviewer.join.invalidTitle')}>{t('interviewer.join.invalidBody')}</StatusPage>)
    return status(<StatusPage tone="danger" icon="!" title={t('candidate.wentWrong')} actions={<Button onClick={() => location.reload()}>{t('common.tryAgain')}</Button>}>{errText(err, t)}</StatusPage>)
  }
  if (replaced) return status(<StatusPage tone="warn" icon="⇄" title={t('verify.replacedTitle')} actions={<Button onClick={() => { devStore.set(null); setDevice(null); setPreview(null); setReplaced(false) }}>{t('verify.useThis')}</Button>}>{t('verify.replacedBody')}</StatusPage>)
  if (!invite && !hrTok) return status(<StatusPage tone="danger" icon="!" title={t('interviewer.join.missingTitle')}>{t('interviewer.join.missingBody')}</StatusPage>)
  if (invite && !preview) return <div className="full-center"><Spinner /></div>

  if (preview?.verify_required) {
    const post = (path, body) => client(null).post(`/room/${sid}/verify/${path}`, { invite_token: invite, ...body })
    return status(<VerifyGate email={preview.email} send={() => post('send')}
      check={async (code) => { const { device: d } = await post('check', { code }); devStore.set(d); setPreview(null); setDevice(d) }} />)
  }

  return (
    <div className="full-center">
      <LangCorner />
      <form className="join-card card raised col gap-16" onSubmit={join}>
        <Logo />
        <div>
          <div className="caps">{preview ? t('interviewer.join.caps', { phase: t(`phase.${preview.type}`), position: preview.position }) : t('interviewer.join.hrCaps')}</div>
          <h2>{preview ? t('interviewer.join.title', { name: preview.candidate_name }) : t('interviewer.join.hrTitle')}</h2>
        </div>
        {preview && (
          <div className="kv small">
            <span>{t('interviewer.join.joiningAs')}</span><span className="mono">{preview.hidden ? t('interviewer.join.observer', { email: preview.email }) : preview.email}</span>
            <span>{t('interviewer.join.scheduled')}</span><span className="mono">{fmtTime(preview.scheduled_at, lang)}</span>
            <span>{t('interviewer.join.status')}</span><span><Pill tone={preview.status === 'in_progress' ? 'ok' : ''}>{t(`state.${preview.status}`)}</Pill></span>
          </div>
        )}
        <Field label={t('interviewer.join.nameLabel')}>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required autoFocus placeholder={t('interviewer.join.namePlaceholder')} />
        </Field>
        {!invite && (
          <Card className="tight">
            <Switch checked={hidden} onChange={setHidden} label={t('interviewer.join.hiddenSwitch')} />
          </Card>
        )}
        {joinErr && <div className="alert danger"><span>{joinErr}</span></div>}
        <Button variant="primary" size="lg" type="submit" loading={busy} disabled={!name.trim()}>{t('interviewer.join.submit')}</Button>
        <p className="small muted-2">{t('interviewer.join.recorded')}</p>
      </form>
    </div>
  )
}
