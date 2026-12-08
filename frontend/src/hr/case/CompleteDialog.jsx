// Complete + outcome mail (SOW-07 §5.1, Q10): nothing is mailed until HR clicks Complete & send.
import { useEffect, useRef, useState } from 'react'
import { errText, hr } from '../../lib/api.js'
import { decisionSwitch, templateApplies } from '../../lib/forms.js'
import { fmtTime } from '../../lib/format.js'
import { Button, Field, Modal, Segmented, useToast } from '../../components/ui.jsx'

export default function CompleteDialog({ caseId, initial = 'hire', initialNote = '', onClose, onDone }) {
  const toast = useToast()
  const [decision, setDecision] = useState(initial)
  const [note, setNote] = useState(initialNote)
  const [mail, setMail] = useState(null)
  const [send, setSend] = useState(true)
  const [busy, setBusy] = useState(false)
  const edited = useRef(false) // HR typed in subject/body: a refetched template must not overwrite it
  const editMail = (patch) => { edited.current = true; setMail((m) => ({ ...m, ...patch })) }
  const changeDecision = (next) => {
    if (next === decision) return
    const ok = edited.current && window.confirm('You edited the mail. Replace it with the template for the new decision?')
    if (decisionSwitch(edited.current, ok) === 'keep') return
    edited.current = false
    setMail(null) // the old template must not be sendable under the new decision
    setDecision(next)
  }
  useEffect(() => {
    let stale = false // a slower response for a decision HR already left must not land
    hr.get(`/cases/${caseId}/outcome-mail?decision=${decision}`)
      .then((m) => { if (!stale && templateApplies(edited.current)) setMail(m) })
      .catch((e) => { if (!stale) toast(errText(e), true) })
    return () => { stale = true }
  }, [caseId, decision]) // eslint-disable-line
  const submit = async () => {
    setBusy(true)
    try {
      const r = await hr.post(`/cases/${caseId}/complete`, { decision, note, send_mail: send, subject: mail.subject, body: mail.body })
      toast(`Case completed · mail ${r.mail_status}`); onDone?.(r)
    } catch (e) { toast(errText(e), true) } finally { setBusy(false) }
  }
  return (
    <Modal caps="Close the case" title="Complete…" onClose={onClose} wide
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!mail || (decision === 'reject' && !note.trim())} onClick={submit}>{send ? 'Complete & send' : 'Complete without mail'}</Button></>}>
      <div className="col gap-16">
        <div className="row wrap">
          <Field label="Decision"><Segmented value={decision} onChange={changeDecision} options={[['hire', 'Hire'], ['reject', 'Reject']]} /></Field>
          <span className="muted-2 small right">Hold is not an outcome — it has no Complete.</span>
        </div>
        <Field label={`Internal note${decision === 'reject' ? ' (required, never mailed)' : ' (never mailed)'}`}><textarea className="textarea" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
        {mail?.already_sent_at && <div className="alert warn small">An outcome mail was already sent on {fmtTime(mail.already_sent_at)}.</div>}
        {mail && (
          <div className="cradle col gap-8">
            <div className="row"><span className="caps">template</span><span className="pill ai">{mail.template}</span><span className="right label-mono-sm muted">To: {mail.to || '— no email on the case'}</span></div>
            <Field label="Subject"><input className="input" value={mail.subject} onChange={(e) => editMail({ subject: e.target.value })} /></Field>
            <Field label="Body (exactly what will be sent — no scores, AI text or integrity data)"><textarea className="textarea" style={{ minHeight: 200 }} value={mail.body} onChange={(e) => editMail({ body: e.target.value })} /></Field>
            <label className="check"><input type="checkbox" checked={send} onChange={(e) => setSend(e.target.checked)} />Send the mail to the candidate <span className="muted-2 small">(untick if already told by phone — logged)</span></label>
          </div>
        )}
      </div>
    </Modal>
  )
}
