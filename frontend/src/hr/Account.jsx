import { useState } from 'react'
import { errText, hr, hrToken } from '../lib/api.js'
import { Button, Card, Field, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'

export default function Account() {
  const toast = useToast()
  const { t } = useT()
  const [cur, setCur] = useState('')
  const [nw, setNw] = useState('')
  return (
    <div className="page page-narrow">
      <div className="page-head"><div><div className="caps">{t('hr.account.caps')}</div><h1>{t('hr.account.title')}</h1></div></div>
      <Card title={t('hr.account.changePassword')}>
        <div className="grid-2">
          <Field label={t('hr.account.current')}><input className="input" type="password" value={cur} onChange={(e) => setCur(e.target.value)} /></Field>
          <Field label={t('hr.account.new')}><input className="input" type="password" value={nw} onChange={(e) => setNw(e.target.value)} /></Field>
        </div>
        <Button className="mt-16" variant="primary" onClick={async () => { try { const r = await hr.put('/auth/password', { current: cur, new: nw }); if (r?.token) hrToken.set(r.token); toast(t('hr.account.changed')); setCur(''); setNw('') } catch (e) { toast(errText(e, t), true) } }}>{t('common.save')}</Button>
        <p className="muted-2 small mt-16">{t('hr.account.forgot')} <span className="mono">docker-compose exec backend python -m scripts.create_hr --reset-password</span></p>
      </Card>
    </div>
  )
}
