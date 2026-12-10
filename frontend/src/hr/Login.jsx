import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { errText, hrToken, request } from '../lib/api.js'
import { Button, Field, Logo } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'

export default function Login() {
  const nav = useNavigate()
  const { t } = useT()
  const [email, setEmail] = useState('hr@voxhire.local')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await request('POST', '/api/auth/login', { body: { email, password } })
      hrToken.set(r.token); nav('/interviews')
    } catch (x) { setErr(errText(x, t)) } finally { setBusy(false) }
  }
  return (
    <div className="full-center">
      <form className="card raised col gap-16" style={{ width: 380 }} onSubmit={submit}>
        <Logo />
        <div><div className="caps">{t('hr.login.console')}</div><h2>{t('hr.login.title')}</h2></div>
        <Field label={t('hr.login.email')}><input className="input" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus /></Field>
        <Field label={t('hr.login.password')}><input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {err && <div className="alert danger small">{err}</div>}
        <Button variant="primary" size="lg" loading={busy}>{t('hr.login.title')}</Button>
        <p className="muted-2 small">{t('hr.login.hint')}</p>
      </form>
    </div>
  )
}
