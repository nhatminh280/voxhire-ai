// Complete + outcome mail (SOW-07 §5.1, Q10): nothing is mailed until HR clicks Complete & send.
import { useEffect, useRef, useState } from 'react'
import { errText, hr } from '../../lib/api.js'
import { decisionSwitch, templateApplies } from '../../lib/forms.js'
import { fmtTime } from '../../lib/format.js'
import { Button, Field, Modal, Segmented, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'
import { mailStatusKey } from '../../lib/phase.js'

export default function CompleteDialog({ caseId, initial = 'hire', initialNote = '', onClose, onDone }) {
  const toast = useToast()
  const { t, lang } = useT()
  const [decision, setDecision] = useState(initial)
  const [note, setNote] = useState(initialNote)
  const [mail, setMail] = useState(null)
  const [send, setSend] = useState(true)
  const [busy, setBusy] = useState(false)
  const edited = useRef(false) // HR typed in subject/body: a refetched template must not overwrite it
  const editMail = (patch) => { edited.current = true; setMail((m) => ({ ...m, ...patch })) }
  const changeDecision = (next) => {
    if (next === decision) return
    const ok = edited.current && window.confirm(t('hr.complete.replaceMail'))
    if (decisionSwitch(edited.current, ok) === 'keep') return
    edited.current = false
    setMail(null) // the old template must not be sendable under the new decision
    setDecision(next)
  }
  useEffect(() => {
    let stale = false // a slower response for a decision HR already left must not land
    hr.get(`/cases/${caseId}/outcome-mail?decision=${decision}`)
      .then((m) => { if (!stale && templateApplies(edited.current)) setMail(m) })
      .catch((e) => { if (!stale) toast(errText(e, t), true) })
    return () => { stale = true }
  }, [caseId, decision]) // eslint-disable-line
  const submit = async () => {
    setBusy(true)
    try {
      const r = await hr.post(`/cases/${caseId}/complete`, { decision, note, send_mail: send, subject: mail.subject, body: mail.body })
      toast(t('hr.complete.done', { status: t(`mail.${mailStatusKey(r.mail_status)}`) })); onDone?.(r)
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false) }
  }
  return (
    <Modal caps={t('hr.complete.caps')} title={t('hr.complete.title')} onClose={onClose} wide
      footer={<><Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" loading={busy} disabled={!mail || (decision === 'reject' && !note.trim())} onClick={submit}>{send ? t('hr.complete.sendBtn') : t('hr.complete.noMailBtn')}</Button></>}>
      <div className="col gap-16">
        <div className="row wrap">
          <Field label={t('hr.complete.decision')}><Segmented value={decision} onChange={changeDecision} options={[['hire', t('hr.decision.hire')], ['reject', t('hr.decision.reject')]]} /></Field>
          <span className="muted-2 small right">{t('hr.complete.holdNote')}</span>
        </div>
        <Field label={decision === 'reject' ? t('hr.complete.noteRequired') : t('hr.complete.note')}><textarea className="textarea" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
        {mail?.already_sent_at && <div className="alert warn small">{t('hr.complete.alreadySent', { when: fmtTime(mail.already_sent_at, lang) })}</div>}
        {mail && (
          <div className="cradle col gap-8">
            <div className="row"><span className="caps">{t('hr.complete.template')}</span><span className="pill ai">{mail.template}</span><span className="right label-mono-sm muted">{t('hr.complete.to')} {mail.to || t('hr.complete.noEmail')}</span></div>
            <Field label={t('hr.complete.subject')}><input className="input" value={mail.subject} onChange={(e) => editMail({ subject: e.target.value })} /></Field>
            <Field label={t('hr.complete.body')}><textarea className="textarea" style={{ minHeight: 200 }} value={mail.body} onChange={(e) => editMail({ body: e.target.value })} /></Field>
            <label className="check"><input type="checkbox" checked={send} onChange={(e) => setSend(e.target.checked)} />{t('hr.complete.sendMail')} <span className="muted-2 small">{t('hr.complete.sendMailHint')}</span></label>
          </div>
        )}
      </div>
    </Modal>
  )
}
