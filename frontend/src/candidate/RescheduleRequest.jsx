// /interview/:sid/reschedule?t= — "Can't make this time?" (SOW-02 §2.4).
import '../rooms.css'
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { client, errText } from '../lib/api.js'
import { fmtTime, fromLocalInput, toLocalInput } from '../lib/format.js'
import { PHASE_TITLE } from '../lib/phase.js'
import { Button, Card, Field, Spinner } from '../components/ui.jsx'
import { CandidateBar, StatusPage, useCandidateToken } from './CandidateEntry.jsx'

const REASON = {
  limit_reached: 'You have already asked to reschedule this step twice. Please reply to the invitation email if you still cannot make it.',
  already_started: 'This step has already started, so it can no longer be moved.',
  not_invited: 'This step is not open for scheduling changes.',
  request_open: null,
}

export default function RescheduleRequest() {
  const { sid } = useParams()
  const token = useCandidateToken(sid)
  const api = client(token)
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [reason, setReason] = useState('')
  const [times, setTimes] = useState([''])
  const [avail, setAvail] = useState('')
  const [busy, setBusy] = useState(false)
  const [formErr, setFormErr] = useState(null)

  const load = useCallback(() => client(token).get(`/c/${sid}/reschedule`).then(setData).catch(setErr), [sid, token])
  useEffect(() => { if (token) load() }, [load, token])

  if (!token) return <StatusPage tone="danger" icon="!" title="This link is incomplete">Open the link exactly as it appears in your email.</StatusPage>
  if (err) {
    if (err.status === 410) return <StatusPage tone="warn" icon="↻" title="This link was replaced">Check your latest email for the new link.</StatusPage>
    return <StatusPage tone="danger" icon="!" title="This link is not valid">{errText(err)}</StatusPage>
  }
  if (!data) return <div className="full-center"><Spinner /></div>

  const back = `/interview/${sid}?t=${encodeURIComponent(token)}`
  const r = data.open_request
  const filled = times.filter(Boolean)
  const valid = reason.trim().length >= 10 && reason.trim().length <= 500 && (filled.length > 0 || avail.trim())

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setFormErr(null)
    try {
      setData(await api.post(`/c/${sid}/reschedule-requests`, { reason: reason.trim(), proposed: filled.map(fromLocalInput), availability_text: avail.trim() || null }))
    } catch (e2) {
      setFormErr(e2.detail === 'proposed_time_out_of_range' ? 'Proposed times must be in the future and within the next 30 days.'
        : REASON[e2.detail] || errText(e2))
    } finally { setBusy(false) }
  }
  const withdraw = async () => {
    setBusy(true)
    try { setData(await api.del(`/c/${sid}/reschedule-requests/${r.id}`)) } catch (e2) { setFormErr(errText(e2)) } finally { setBusy(false) }
  }

  return (
    <div className="app">
      <CandidateBar title={`${PHASE_TITLE[data.type]} · ${data.candidate_name}`} />
      <main className="page page-narrow">
        <div className="page-head">
          <div><div className="caps">{data.position}</div><h1>Can't make this time?</h1></div>
        </div>
        <Card className="mb-16">
          <div className="kv"><span>Current time</span><span className="mono">{fmtTime(data.scheduled_at)}</span><span>Time zone</span><span className="mono">Asia/Ho_Chi_Minh (UTC+7)</span></div>
        </Card>
        {r ? (
          <Card caps="Request sent" title="HR has your request">
            <div className="kv">
              <span>Reason</span><span>{r.reason}</span>
              {r.proposed?.length > 0 && <><span>Proposed</span><span className="mono">{r.proposed.map((p) => fmtTime(p.start)).join(' · ')}</span></>}
              {r.availability_text && <><span>Availability</span><span>{r.availability_text}</span></>}
              <span>Sent</span><span className="mono">{fmtTime(r.created_at)}</span>
            </div>
            <p className="muted mt-16">HR will reply by email. Until then your current time still stands.</p>
            {formErr && <div className="alert danger mt-16"><span>{formErr}</span></div>}
            <div className="row mt-24">
              <Button onClick={withdraw} loading={busy}>I can make it after all</Button>
              <Link className="btn ghost" to={back}>Back to the interview page</Link>
            </div>
          </Card>
        ) : !data.allowed ? (
          <Card>
            <div className="alert warn"><span>{REASON[data.reason] || 'Rescheduling is not available for this step.'}</span></div>
            <Link className="btn ghost mt-16" to={back}>Back to the interview page</Link>
          </Card>
        ) : (
          <form onSubmit={submit}>
            <Card caps="Your request" title="Tell HR what works for you">
              <div className="col gap-16">
                <Field label="Reason" hint={`${reason.trim().length} / 500 — at least 10 characters`}>
                  <textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} required placeholder="e.g. I have a university exam that morning." />
                </Field>
                <div className="field">
                  <span>Proposed times (up to 3, Vietnam time)</span>
                  {times.map((t, i) => (
                    <div key={i} className="row gap-8">
                      <input className="input mono" type="datetime-local" value={t} min={toLocalInput(new Date().toISOString())}
                        onChange={(e) => setTimes(times.map((x, j) => (j === i ? e.target.value : x)))} aria-label={`Proposed time ${i + 1}`} />
                      {times.length > 1 && <button type="button" className="btn icon ghost" aria-label="Remove this time" onClick={() => setTimes(times.filter((_, j) => j !== i))}>✕</button>}
                    </div>
                  ))}
                  {times.length < 3 && <button type="button" className="btn sm ghost" style={{ alignSelf: 'flex-start' }} onClick={() => setTimes([...times, ''])}>＋ Add another time</button>}
                </div>
                <Field label="Or describe your availability" hint="Optional if you proposed a time">
                  <textarea className="textarea" value={avail} onChange={(e) => setAvail(e.target.value)} maxLength={500} placeholder="e.g. Weekday afternoons after 2 pm next week." />
                </Field>
                {formErr && <div className="alert danger"><span>{formErr}</span></div>}
                <div className="row">
                  <Button variant="primary" type="submit" loading={busy} disabled={!valid}>Send request</Button>
                  <Link className="btn ghost" to={back}>Cancel</Link>
                </div>
              </div>
            </Card>
          </form>
        )}
      </main>
    </div>
  )
}
