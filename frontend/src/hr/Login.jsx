import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { errText, hrToken, request } from '../lib/api.js'
import { Button, Field, Logo } from '../components/ui.jsx'

export default function Login() {
  const nav = useNavigate()
  const [email, setEmail] = useState('hr@voxhire.local')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await request('POST', '/api/auth/login', { body: { email, password } })
      hrToken.set(r.token); nav('/interviews')
    } catch (x) { setErr(errText(x)) } finally { setBusy(false) }
  }
  return (
    <div className="full-center">
      <form className="card raised col gap-16" style={{ width: 380 }} onSubmit={submit}>
        <Logo />
        <div><div className="caps">HR console</div><h2>Sign in</h2></div>
        <Field label="Email"><input className="input" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus /></Field>
        <Field label="Password"><input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {err && <div className="alert danger small">{err}</div>}
        <Button variant="primary" size="lg" loading={busy}>Sign in</Button>
        <p className="muted-2 small">One HR account per platform. Interviewers and candidates join through the links they receive by mail.</p>
      </form>
    </div>
  )
}
