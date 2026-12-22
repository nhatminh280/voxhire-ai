// /interview/:sid/reschedule?t= — "Can't make this time?" (SOW-02 §2.4).
import '../rooms.css'
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { client, errText } from '../lib/api.js'
import { fmtTime, fromLocalInput, toLocalInput, TZ } from '../lib/format.js'
import { Button, Card, Field, Spinner } from '../components/ui.jsx'
import { useCaseLang, useT } from '../i18n/I18nProvider.jsx'
import { CandidateBar, StatusPage, useCandidateLink, useCandidateToken } from './CandidateEntry.jsx'

export default function RescheduleRequest() {
  const { sid } = useParams()
  const { t, lang } = useT()
  const token = useCandidateToken(sid)
  const link = useCandidateLink(sid)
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
  useCaseLang(data?.language, sid)

  if (!token) return <StatusPage tone="danger" icon="!" title={t('candidate.incomplete.title')}>{t('candidate.incomplete.body')}</StatusPage>
  if (err) {
    if (err.status === 410) return <StatusPage tone="warn" icon="↻" title={t('candidate.replaced.title')}>{t('candidate.replaced.bodyShort')}</StatusPage>
    return <StatusPage tone="danger" icon="!" title={t('candidate.invalid.title')}>{errText(err, t)}</StatusPage>
  }
  if (!data) return <div className="full-center"><Spinner /></div>

  const back = `/interview/${sid}?t=${encodeURIComponent(link || token)}`
  const r = data.open_request
  const filled = times.filter(Boolean)
  const valid = reason.trim().length >= 10 && reason.trim().length <= 500 && (filled.length > 0 || avail.trim())

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setFormErr(null)
    try {
      setData(await api.post(`/c/${sid}/reschedule-requests`, { reason: reason.trim(), proposed: filled.map(fromLocalInput), availability_text: avail.trim() || null }))
    } catch (e2) {
      setFormErr(errText(e2, t))
    } finally { setBusy(false) }
  }
  const withdraw = async () => {
    setBusy(true)
    try { setData(await api.del(`/c/${sid}/reschedule-requests/${r.id}`)) } catch (e2) { setFormErr(errText(e2, t)) } finally { setBusy(false) }
  }

  return (
    <div className="app">
      <CandidateBar title={[t(`phase.${data.type}`), data.candidate_name].filter(Boolean).join(' · ')} />
      <main className="page page-narrow">
        <div className="page-head">
          <div><div className="caps">{data.position}</div><h1>{t('candidate.reschedule.title')}</h1></div>
        </div>
        <Card className="mb-16">
          <div className="kv"><span>{t('candidate.reschedule.currentTime')}</span><span className="mono">{fmtTime(data.scheduled_at, lang)}</span><span>{t('candidate.reschedule.timeZone')}</span><span className="mono">{TZ} (UTC+7)</span></div>
        </Card>
        {r ? (
          <Card caps={t('candidate.reschedule.requestSent')} title={t('candidate.reschedule.hasRequest')}>
            <div className="kv">
              {r.reason && <><span>{t('candidate.reschedule.reason')}</span><span>{r.reason}</span></>}
              {r.proposed?.length > 0 && <><span>{t('candidate.reschedule.proposed')}</span><span className="mono">{r.proposed.map((p) => fmtTime(p.start, lang)).join(' · ')}</span></>}
              {r.availability_text && <><span>{t('candidate.reschedule.availability')}</span><span>{r.availability_text}</span></>}
              <span>{t('candidate.reschedule.sent')}</span><span className="mono">{fmtTime(r.created_at, lang)}</span>
            </div>
            <p className="muted mt-16">{t('candidate.reschedule.replyNote')}</p>
            {formErr && <div className="alert danger mt-16"><span>{formErr}</span></div>}
            <div className="row mt-24">
              <Button onClick={withdraw} loading={busy}>{t('candidate.reschedule.withdraw')}</Button>
              <Link className="btn ghost" to={back}>{t('candidate.reschedule.backToPage')}</Link>
            </div>
          </Card>
        ) : !data.allowed ? (
          <Card>
            <div className="alert warn"><span>{data.reason ? t(`errors.${data.reason}`) : t('candidate.reschedule.notAvailable')}</span></div>
            <Link className="btn ghost mt-16" to={back}>{t('candidate.reschedule.backToPage')}</Link>
          </Card>
        ) : (
          <form onSubmit={submit}>
            <Card caps={t('candidate.reschedule.yourRequest')} title={t('candidate.reschedule.tell')}>
              <div className="col gap-16">
                <Field label={t('candidate.reschedule.reasonLabel')} hint={t('candidate.reschedule.reasonHint', { n: reason.trim().length })}>
                  <textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} required placeholder={t('candidate.reschedule.reasonPlaceholder')} />
                </Field>
                <div className="field">
                  <span>{t('candidate.reschedule.proposedTimes')}</span>
                  {times.map((slot, i) => (
                    <div key={i} className="row gap-8">
                      <input className="input mono" type="datetime-local" value={slot} min={toLocalInput(new Date().toISOString())}
                        onChange={(e) => setTimes(times.map((x, j) => (j === i ? e.target.value : x)))} aria-label={t('candidate.reschedule.proposedTime', { n: i + 1 })} />
                      {times.length > 1 && <button type="button" className="btn icon ghost" aria-label={t('candidate.reschedule.removeTime')} onClick={() => setTimes(times.filter((_, j) => j !== i))}>✕</button>}
                    </div>
                  ))}
                  {times.length < 3 && <button type="button" className="btn sm ghost" style={{ alignSelf: 'flex-start' }} onClick={() => setTimes([...times, ''])}>{t('candidate.reschedule.addTime')}</button>}
                </div>
                <Field label={t('candidate.reschedule.availLabel')} hint={t('candidate.reschedule.availHint')}>
                  <textarea className="textarea" value={avail} onChange={(e) => setAvail(e.target.value)} maxLength={500} placeholder={t('candidate.reschedule.availPlaceholder')} />
                </Field>
                {formErr && <div className="alert danger"><span>{formErr}</span></div>}
                <div className="row">
                  <Button variant="primary" type="submit" loading={busy} disabled={!valid}>{t('candidate.reschedule.send')}</Button>
                  <Link className="btn ghost" to={back}>{t('candidate.reschedule.cancel')}</Link>
                </div>
              </div>
            </Card>
          </form>
        )}
      </main>
    </div>
  )
}
