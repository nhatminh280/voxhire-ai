// /join/:sid?i=<invite token> (or HR without `i`, optionally hidden) → name → InterviewerRoom.
import '../rooms.css'
import { lazy, Suspense, useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { client, errText, hrToken, scopedToken } from '../lib/api.js'
import { fmtTime } from '../lib/format.js'
import { PHASE_TITLE } from '../lib/phase.js'
import { Button, Card, Field, Logo, Pill, Spinner, Switch } from '../components/ui.jsx'
import { StatusPage } from '../candidate/CandidateEntry.jsx'

const InterviewerRoom = lazy(() => import('./InterviewerRoom.jsx'))
const nameStore = {
  get: () => { try { return localStorage.getItem('vx_iv_name') || '' } catch { return '' } },
  set: (v) => { try { localStorage.setItem('vx_iv_name', v) } catch { /* ignore */ } },
}

export default function InterviewerJoin() {
  const { sid } = useParams()
  const [params] = useSearchParams()
  const invite = params.get('i')
  const store = scopedToken('iv', sid)
  const hrTok = hrToken.get()
  const [token, setToken] = useState(() => store.get() || null)
  const [preview, setPreview] = useState(null)
  const [err, setErr] = useState(null)
  const [name, setName] = useState(nameStore.get())
  const [hidden, setHidden] = useState(true)
  const [busy, setBusy] = useState(false)
  const [joinErr, setJoinErr] = useState(null)

  useEffect(() => {
    if (token || !invite) return
    client(null).post(`/room/${sid}/invite-info`, { invite_token: invite }).then((p) => {
      setPreview(p)
      if (!nameStore.get() && p.last_name) setName(p.last_name)
    }).catch(setErr)
  }, [sid, invite, token])

  const join = async (e) => {
    e.preventDefault()
    setBusy(true); setJoinErr(null)
    try {
      const body = invite ? { name: name.trim(), invite_token: invite } : { name: name.trim(), hidden }
      const r = await client(invite ? null : hrTok).post(`/room/${sid}/join`, body)
      nameStore.set(name.trim())
      store.set(r.token)
      setToken(r.token)
    } catch (e) {
      if (e.status === 409 && e.detail === 'room_full') setErr(e)
      else if ([403, 410].includes(e.status) || String(e.detail).startsWith('phase_')) setErr(e)
      else setJoinErr(errText(e))
    } finally { setBusy(false) }
  }
  const leave = () => { store.set(''); setToken(null) }

  if (token) {
    return <Suspense fallback={<div className="full-center"><Spinner /></div>}><InterviewerRoom sid={sid} token={token} onInvalid={leave} /></Suspense>
  }
  if (err) {
    const d = err.detail
    if (d === 'room_full') return <StatusPage tone="warn" icon="■" title="The room is full">This call already has the maximum number of interviewers. Ask HR if you should replace someone.</StatusPage>
    if (d === 'link_revoked') return <StatusPage tone="danger" icon="✕" title="This invite was revoked">HR removed this invitation. Contact HR if you think this is a mistake.</StatusPage>
    if (err.status === 410) return <StatusPage tone="warn" icon="⏱" title="This invite has expired">Ask HR for a new link.</StatusPage>
    if (String(d).startsWith('phase_')) return <StatusPage tone="dim" icon="■" title="This phase has ended">The call is over. Thank you.</StatusPage>
    if (err.status === 403 || err.status === 401) return <StatusPage tone="danger" icon="!" title="This invite is not valid">Open the link exactly as it appears in your email.</StatusPage>
    return <StatusPage tone="danger" icon="!" title="Something went wrong" actions={<Button onClick={() => location.reload()}>Try again</Button>}>{errText(err)}</StatusPage>
  }
  if (!invite && !hrTok) return <StatusPage tone="danger" icon="!" title="Invite missing">Open the personal link from your invitation email.</StatusPage>
  if (invite && !preview) return <div className="full-center"><Spinner /></div>

  return (
    <div className="full-center">
      <form className="join-card card raised col gap-16" onSubmit={join}>
        <Logo />
        <div>
          <div className="caps">{preview ? `${PHASE_TITLE[preview.type]} · ${preview.position}` : 'HR'}</div>
          <h2>{preview ? `Interview with ${preview.candidate_name}` : 'Join the call as HR'}</h2>
        </div>
        {preview && (
          <div className="kv small">
            <span>Joining as</span><span className="mono">{preview.email}{preview.hidden && ' · observer'}</span>
            <span>Scheduled</span><span className="mono">{fmtTime(preview.scheduled_at)}</span>
            <span>Status</span><span><Pill tone={preview.status === 'in_progress' ? 'ok' : ''}>{preview.status.replace('_', ' ')}</Pill></span>
          </div>
        )}
        <Field label="Your name (shown to the candidate)">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required autoFocus placeholder="e.g. Minh Nguyen" />
        </Field>
        {!invite && (
          <Card className="tight">
            <Switch checked={hidden} onChange={setHidden} label="Join hidden — watch without camera or microphone; nobody sees you" />
          </Card>
        )}
        {joinErr && <div className="alert danger"><span>{joinErr}</span></div>}
        <Button variant="primary" size="lg" type="submit" loading={busy} disabled={!name.trim()}>Join the call →</Button>
        <p className="small muted-2">Your camera and microphone are used in the call; the candidate's session is recorded.</p>
      </form>
    </div>
  )
}
