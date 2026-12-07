import { useState } from 'react'
import { errText, hr, hrToken } from '../lib/api.js'
import { Button, Card, Field, useToast } from '../components/ui.jsx'

export default function Account() {
  const toast = useToast()
  const [cur, setCur] = useState('')
  const [nw, setNw] = useState('')
  return (
    <div className="page page-narrow">
      <div className="page-head"><div><div className="caps">Account</div><h1>The HR account</h1></div></div>
      <Card title="Change password">
        <div className="grid-2">
          <Field label="Current"><input className="input" type="password" value={cur} onChange={(e) => setCur(e.target.value)} /></Field>
          <Field label="New (≥ 8 characters)"><input className="input" type="password" value={nw} onChange={(e) => setNw(e.target.value)} /></Field>
        </div>
        <Button className="mt-16" variant="primary" onClick={async () => { try { const r = await hr.put('/auth/password', { current: cur, new: nw }); if (r?.token) hrToken.set(r.token); toast('Password changed'); setCur(''); setNw('') } catch (e) { toast(errText(e), true) } }}>Save</Button>
        <p className="muted-2 small mt-16">Forgot it? On the server: <span className="mono">docker-compose exec backend python -m scripts.create_hr --reset-password</span></p>
      </Card>
    </div>
  )
}
