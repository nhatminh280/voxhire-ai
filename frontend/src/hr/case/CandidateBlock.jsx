// Candidate + role block (SOW-08 §2) with the duplicate / prior-cheating check (SOW-01 §4).
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { errText, hr } from '../../lib/api.js'
import { normEmail, normPhone } from '../../lib/normalize.js'
import { DOC_ACCEPT, DOC_MAX_CHARS, docErrorText } from '../../lib/docText.js'
import { Button, Field, Icon, Modal, Pill, Segmented, useConfirm, useToast } from '../../components/ui.jsx'

export function useLookup(email, phone, excludeCase) {
  const [res, setRes] = useState(null)
  useEffect(() => {
    const e = normEmail(email), p = normPhone(phone)
    if (!e && !p) { setRes(null); return undefined }
    const t = setTimeout(() => {
      hr.get(`/candidates/lookup?email=${encodeURIComponent(e || '')}&phone=${encodeURIComponent(p || '')}&exclude_case=${excludeCase || ''}`)
        .then(setRes).catch(() => setRes(null))
    }, 500)
    return () => clearTimeout(t)
  }, [email, phone, excludeCase])
  return res
}

export function DuplicateModal({ lookup, onSame, onDifferent, onCancel }) {
  const [mode, setMode] = useState('choose')
  const [reason, setReason] = useState('')
  const total = lookup.candidates.reduce((n, c) => n + c.cases.length, 0)
  const confirmed = lookup.candidates.flatMap((c) => c.cases).filter((x) => x.integrity.confirmed > 0)
  const unrev = lookup.candidates.flatMap((c) => c.cases).reduce((n, x) => n + x.integrity.unreviewed, 0)
  return (
    <Modal caps="Duplicate check" title={`This person was interviewed before (${total} earlier application${total > 1 ? 's' : ''})`} onClose={onCancel} wide>
      <div className="col gap-8">
        {confirmed.length > 0 && <div className="alert danger"><Pill tone="danger" dot>confirmed</Pill><span>Flagged for possible cheating, <b>confirmed by HR</b> in {confirmed.length} earlier interview{confirmed.length > 1 ? 's' : ''}.</span></div>}
        {unrev > 0 && <div className="alert warn"><Pill tone="human" dot>unreviewed</Pill><span>{unrev} integrity signal{unrev > 1 ? 's' : ''} not reviewed yet — these are not cheating until HR confirms them.</span></div>}
        {lookup.candidates.map((c) => (
          <div key={c.id} className="cradle">
            <div className="row mb-8"><b style={{ color: 'var(--text)' }}>{c.full_name}</b><span className="right label-mono-sm muted">matched on {c.match.join(' + ')}</span></div>
            <table className="table">
              <thead><tr><th>Position</th><th>Month</th><th>Status</th><th>Decision</th><th>Integrity</th><th /></tr></thead>
              <tbody>{c.cases.map((x) => (
                <tr key={x.interview_id}>
                  <td>{x.position}</td><td className="mono small">{x.created_month}</td><td className="small">{x.status} · reached P{x.phase_reached}</td>
                  <td>{x.final_decision ? <Pill>{x.final_decision}</Pill> : '—'}</td>
                  <td className="small">{x.integrity.confirmed ? <span className="danger-text">{x.integrity.confirmed} confirmed </span> : null}{x.integrity.unreviewed ? <span className="warn-text">{x.integrity.unreviewed} unreviewed</span> : null}{!x.integrity.confirmed && !x.integrity.unreviewed && '—'}</td>
                  <td><Link to={`/interviews/${x.interview_id}`} target="_blank">open <Icon name="external" size={12} /></Link></td>
                </tr>))}</tbody>
            </table>
          </div>
        ))}
        {mode === 'different' && (
          <Field label="Why is this a different person? (required, logged)"><textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. shared family phone number" autoFocus /></Field>
        )}
      </div>
      <div className="row mt-24" style={{ justifyContent: 'flex-end' }}>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
        {mode === 'choose' ? <Button onClick={() => setMode('different')}>Different person…</Button>
          : <Button disabled={reason.trim().length < 5} onClick={() => onDifferent(reason.trim())}>Create as a different person</Button>}
        {lookup.candidates.length === 1 && <Button variant="primary" onClick={() => onSame(lookup.candidates[0].id)}>Same person — continue</Button>}
        {lookup.candidates.length > 1 && lookup.candidates.map((c) => <Button key={c.id} variant="primary" onClick={() => onSame(c.id)}>Same as {c.full_name}</Button>)}
      </div>
    </Modal>
  )
}

// "Load from file" under the JD / CV box (#45): the text of a PDF, DOCX or TXT file is read in the browser and put in the
// box for HR to check and edit before saving. The file itself is never uploaded nor stored.
function LoadFromFile({ what, current, onText }) {
  const toast = useToast()
  const ask = useConfirm()
  const input = useRef(null)
  const [busy, setBusy] = useState(false)
  const pick = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = '' // the same file can be picked again
    if (!file) return
    if (current.trim() && !await ask({ title: `Replace the ${what} text?`, body: `The box gets the text of “${file.name}”. You can still edit it before saving.`, confirmLabel: 'Replace' })) return
    setBusy(true)
    try {
      const { readDocText } = await import('../../lib/readDoc.js')
      const { text, cut } = await readDocText(file)
      onText(text)
      toast(`${what} read from ${file.name}: ${text.length.toLocaleString()} characters${cut ? ` (cut to the first ${DOC_MAX_CHARS.toLocaleString()})` : ''}. Check it before saving.`)
    } catch (err) {
      if (!err?.code) console.warn('reading the file failed', err) // a library error: the console keeps it for a bug report
      toast(docErrorText(err?.code), true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="row gap-8 mt-8 wrap">
      <input ref={input} type="file" accept={DOC_ACCEPT} hidden onChange={pick} />
      <Button size="sm" variant="ghost" loading={busy} onClick={() => input.current?.click()}>Load from file</Button>
      <span className="small muted-2">PDF, DOCX or TXT, read in your browser (the file is not uploaded)</span>
    </div>
  )
}

export default function CandidateBlock({ data, onCreated, onSaved }) {
  const toast = useToast()
  const isNew = !data
  const [f, setF] = useState(() => ({
    name: data?.candidate_name || '', email: data?.candidate_email || '', phone: data?.candidate_phone || '',
    position: data?.position || '', language: data?.language || 'en', jd_text: data?.jd_text || '', cv_text: data?.cv_text || '',
  }))
  const [docs, setDocs] = useState(false)
  const [busy, setBusy] = useState(false)
  const [modal, setModal] = useState(null)
  const seen = useRef(new Set())
  const lookup = useLookup(f.email, f.phone, data?.id)
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }))
  const dirty = data && ['name', 'email', 'phone', 'position', 'language', 'jd_text', 'cv_text'].some((k) => (f[k] || '') !== ((k === 'name' ? data.candidate_name : k === 'email' ? data.candidate_email : k === 'phone' ? data.candidate_phone : data[k]) || ''))

  const create = async (extra = {}) => {
    setBusy(true)
    try {
      const body = { position: f.position, language: f.language, jd_text: f.jd_text || null, cv_text: f.cv_text || null, candidate: { name: f.name, email: f.email || null, phone: f.phone || null }, ...extra }
      const c = await hr.post('/cases', body)
      toast('Candidate saved — the three phases are ready'); onCreated(c)
    } catch (e) { toast(errText(e), true) } finally { setBusy(false); setModal(null) }
  }
  const save = async (extra = {}) => {
    setBusy(true)
    try { onSaved(await hr.put(`/cases/${data.id}`, { ...f, ...extra })); toast('Saved') } catch (e) { toast(errText(e), true) } finally { setBusy(false); setModal(null) }
  }
  const onSave = () => {
    const key = `${normEmail(f.email)}|${normPhone(f.phone)}`
    if (lookup?.candidates?.length && !seen.current.has(key)) {
      const otherThanSelf = lookup.candidates.filter((c) => c.id !== data?.candidate_id)
      if (otherThanSelf.length) { seen.current.add(key); setModal({ ...lookup, candidates: otherThanSelf }); return }
    }
    isNew ? create() : save()
  }

  return (
    <section className="card raised">
      <div className="card-head">
        <div className="grow"><div className="caps">{isNew ? 'New candidate' : 'Candidate'}</div><h3>{isNew ? 'Who are we interviewing?' : 'Details'}</h3></div>
        {lookup?.flagged && <Pill tone="danger" dot>confirmed flag before</Pill>}
        {!lookup?.flagged && lookup?.candidates?.some((c) => c.id !== data?.candidate_id) && <Pill tone="human" dot>interviewed before</Pill>}
      </div>
      <div className="grid-3">
        <Field label="Full name"><input className="input" value={f.name} onChange={set('name')} placeholder="Nguyen Van A" /></Field>
        <Field label="Email"><input className="input mono" value={f.email} onChange={set('email')} placeholder="a@example.com" /></Field>
        <Field label="Phone"><input className="input mono" value={f.phone} onChange={set('phone')} placeholder="0912 345 678" /></Field>
      </div>
      <div className="grid-3 mt-16">
        <Field label="Position"><input className="input" value={f.position} onChange={set('position')} placeholder="Backend Engineer" /></Field>
        <Field label="Language of the case"><Segmented value={f.language} onChange={(v) => setF((x) => ({ ...x, language: v }))} options={[['en', 'English'], ['vi', 'Tiếng Việt']]} /></Field>
        <div className="row" style={{ alignItems: 'flex-end', justifyContent: 'flex-end' }}>
          <Button variant="ghost" size="sm" onClick={() => setDocs((d) => !d)}><Icon name={docs ? 'chevronDown' : 'chevronRight'} size={12} />JD / CV (optional)</Button>
          <Button variant="primary" loading={busy} disabled={!f.name.trim() || !f.position.trim() || (!f.email.trim() && !f.phone.trim()) || (!isNew && !dirty)} onClick={onSave}>{isNew ? 'Save & create phases' : 'Save'}</Button>
        </div>
      </div>
      {docs && (
        <div className="grid-2 mt-16">
          <div>
            <Field label="Job description"><textarea className="textarea" value={f.jd_text} onChange={set('jd_text')} /></Field>
            <LoadFromFile what="JD" current={f.jd_text} onText={(t) => setF((x) => ({ ...x, jd_text: t }))} />
          </div>
          <div>
            <Field label="CV (paste text or load a file)"><textarea className="textarea" value={f.cv_text} onChange={set('cv_text')} /></Field>
            <LoadFromFile what="CV" current={f.cv_text} onText={(t) => setF((x) => ({ ...x, cv_text: t }))} />
          </div>
        </div>
      )}
      {modal && (
        <DuplicateModal lookup={modal} onCancel={() => setModal(null)}
          onSame={(cid) => (isNew ? create({ candidate_id: cid }) : save({ relink_candidate_id: cid }))}
          onDifferent={(reason) => (isNew ? create({ override_reason: reason }) : save())} />
      )}
    </section>
  )
}
