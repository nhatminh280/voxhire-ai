// The code step of a mailed link (LINK_OTP), for candidates and interviewers: send → type six digits → in.
import '../rooms.css'
import { useEffect, useState } from 'react'
import { errText } from '../lib/api.js'
import { useT } from '../i18n/I18nProvider.jsx'
import { Button, Field, Logo } from './ui.jsx'

export default function VerifyGate({ email, company, send, check }) {
  const { t } = useT()
  const [code, setCode] = useState('')
  const [sent, setSent] = useState(false)
  const [wait, setWait] = useState(0)
  const [busy, setBusy] = useState(null) // send | check
  const [err, setErr] = useState(null)
  useEffect(() => {
    if (wait <= 0) return
    const id = setTimeout(() => setWait(wait - 1), 1000)
    return () => clearTimeout(id)
  }, [wait])

  const onSend = async () => {
    setBusy('send'); setErr(null)
    try { const r = await send(); setSent(true); setCode(''); setWait(r.resend_s) } catch (e) { setErr(errText(e, t)) } finally { setBusy(null) }
  }
  const onCheck = async (e) => {
    e.preventDefault()
    setBusy('check'); setErr(null)
    try { await check(code) } catch (e2) { setErr(errText(e2, t)); setCode(''); setBusy(null) }
  }
  return (
    <div className="full-center">
      <form className="join-card card raised col gap-16" onSubmit={onCheck}>
        <Logo />
        <div>
          {company && <div className="caps">{company}</div>}
          <h2>{t('verify.title')}</h2>
        </div>
        <p className="muted">{t(sent ? 'verify.sent' : 'verify.body', { email })}</p>
        <Button type="button" variant={sent ? undefined : 'primary'} size={sent ? undefined : 'lg'} onClick={onSend} loading={busy === 'send'} disabled={wait > 0 || busy === 'check'}>
          {wait > 0 ? t('verify.wait', { n: wait }) : t(sent ? 'verify.again' : 'verify.send')}
        </Button>
        <Field label={t('verify.label')}>
          <input className="input mono code-input" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
            inputMode="numeric" autoComplete="one-time-code" placeholder="••••••" />
        </Field>
        {err && <div className="alert danger" role="alert"><span>{err}</span></div>}
        <Button variant={sent || code ? 'primary' : undefined} size="lg" type="submit" loading={busy === 'check'} disabled={code.length !== 6 || busy === 'send'}>{t('verify.submit')}</Button>
        <p className="small muted-2">{t('verify.help')}</p>
      </form>
    </div>
  )
}
