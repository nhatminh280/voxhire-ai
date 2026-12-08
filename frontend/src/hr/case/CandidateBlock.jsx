// Candidate + role block (SOW-08 §2) with the duplicate / prior-cheating check (SOW-01 §4).
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { errText, hr } from '../../lib/api.js'
import { normEmail, normPhone } from '../../lib/normalize.js'
import { DOC_ACCEPT, DOC_MAX_BYTES, DOC_MAX_CHARS } from '../../lib/docText.js'
import { Button, Field, Modal, Pill, Segmented, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'

const DOC_ERRORS = ['too_large', 'unsupported', 'old_word', 'scanned', 'empty', 'encrypted']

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
  const { t } = useT()
  const [mode, setMode] = useState('choose')
  const [reason, setReason] = useState('')
  const total = lookup.candidates.reduce((n, c) => n + c.cases.length, 0)
  const confirmed = lookup.candidates.flatMap((c) => c.cases).filter((x) => x.integrity.confirmed > 0)
  const unrev = lookup.candidates.flatMap((c) => c.cases).reduce((n, x) => n + x.integrity.unreviewed, 0)
  return (
    <Modal caps={t('hr.dup.caps')} title={t('hr.dup.title', { n: total })} onClose={onCancel} wide>
      <div className="col gap-8">
        {confirmed.length > 0 && <div className="alert danger"><Pill tone="danger" dot>{t('hr.dup.confirmedPill')}</Pill><span>{t('hr.dup.flaggedPre')} <b>{t('hr.dup.flaggedBold')}</b> {t('hr.dup.flaggedPost', { n: confirmed.length })}</span></div>}
        {unrev > 0 && <div className="alert warn"><Pill tone="human" dot>{t('hr.dup.unreviewedPill')}</Pill><span>{t('hr.dup.unreviewedText', { n: unrev })}</span></div>}
        {lookup.candidates.map((c) => (
          <div key={c.id} className="cradle">
            <div className="row mb-8"><b style={{ color: 'var(--text)' }}>{c.full_name}</b><span className="right label-mono-sm muted">{t('hr.dup.matched', { by: c.match.map((m) => t(`hr.dup.match.${m}`)).join(' + ') })}</span></div>
            <table className="table">
              <thead><tr><th>{t('hr.dup.thPosition')}</th><th>{t('hr.dup.thMonth')}</th><th>{t('hr.dup.thStatus')}</th><th>{t('hr.dup.thDecision')}</th><th>{t('hr.dup.thIntegrity')}</th><th /></tr></thead>
              <tbody>{c.cases.map((x) => (
                <tr key={x.interview_id}>
                  <td>{x.position}</td><td className="mono small">{x.created_month}</td><td className="small">{x.status} · {t('hr.dup.reached', { n: x.phase_reached })}</td>
                  <td>{x.final_decision ? <Pill>{t(`hr.decision.${x.final_decision}`)}</Pill> : '—'}</td>
                  <td className="small">{x.integrity.confirmed ? <span className="danger-text">{t('hr.list.confirmed', { n: x.integrity.confirmed })} </span> : null}{x.integrity.unreviewed ? <span className="warn-text">{t('hr.list.unreviewed', { n: x.integrity.unreviewed })}</span> : null}{!x.integrity.confirmed && !x.integrity.unreviewed && '—'}</td>
                  <td><Link to={`/interviews/${x.interview_id}`} target="_blank">{t('hr.dup.open')}</Link></td>
                </tr>))}</tbody>
            </table>
          </div>
        ))}
        {mode === 'different' && (
          <Field label={t('hr.dup.whyDifferent')}><textarea className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} placeholder={t('hr.dup.whyPlaceholder')} autoFocus /></Field>
        )}
      </div>
      <div className="row mt-24" style={{ justifyContent: 'flex-end' }}>
        <Button variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>
        {mode === 'choose' ? <Button onClick={() => setMode('different')}>{t('hr.dup.differentBtn')}</Button>
          : <Button disabled={reason.trim().length < 5} onClick={() => onDifferent(reason.trim())}>{t('hr.dup.createDifferent')}</Button>}
        {lookup.candidates.length === 1 && <Button variant="primary" onClick={() => onSame(lookup.candidates[0].id)}>{t('hr.dup.same')}</Button>}
        {lookup.candidates.length > 1 && lookup.candidates.map((c) => <Button key={c.id} variant="primary" onClick={() => onSame(c.id)}>{t('hr.dup.sameAs', { name: c.full_name })}</Button>)}
      </div>
    </Modal>
  )
}

// "Load from file" under the JD / CV box (#45): the text of a PDF, DOCX or TXT file is read in the browser and put in the
// box for HR to check and edit before saving. The file itself is never uploaded nor stored.
function LoadFromFile({ what, current, onText }) {
  const toast = useToast()
  const { t, lang } = useT()
  const input = useRef(null)
  const [busy, setBusy] = useState(false)
  const pick = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = '' // the same file can be picked again
    if (!file) return
    if (current.trim() && !window.confirm(t('hr.file.replace', { what, name: file.name }))) return
    setBusy(true)
    try {
      const { readDocText } = await import('../../lib/readDoc.js')
      const { text, cut } = await readDocText(file)
      onText(text)
      toast(t(cut ? 'hr.file.readCut' : 'hr.file.read', { what, name: file.name, chars: text.length.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-GB'), max: DOC_MAX_CHARS.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-GB') }))
    } catch (err) {
      if (!err?.code) console.warn('reading the file failed', err) // a library error: the console keeps it for a bug report
      toast(t(`hr.docError.${DOC_ERRORS.includes(err?.code) ? err.code : 'unknown'}`, { mb: DOC_MAX_BYTES / 1024 / 1024 }), true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="row gap-8 mt-8 wrap">
      <input ref={input} type="file" accept={DOC_ACCEPT} hidden onChange={pick} />
      <Button size="sm" variant="ghost" loading={busy} onClick={() => input.current?.click()}>{t('hr.file.load')}</Button>
      <span className="small muted-2">{t('hr.file.hint')}</span>
    </div>
  )
}

export default function CandidateBlock({ data, onCreated, onSaved }) {
  const toast = useToast()
  const { t, lang } = useT()
  const isNew = !data
  const [f, setF] = useState(() => ({
    name: data?.candidate_name || '', email: data?.candidate_email || '', phone: data?.candidate_phone || '',
    position: data?.position || '', language: data?.language || lang, // a new case starts in the HR's UI language jd_text: data?.jd_text || '', cv_text: data?.cv_text || '',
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
      toast(t('hr.cand.created')); onCreated(c)
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false); setModal(null) }
  }
  const save = async (extra = {}) => {
    setBusy(true)
    try { onSaved(await hr.put(`/cases/${data.id}`, { ...f, ...extra })); toast(t('hr.cand.saved')) } catch (e) { toast(errText(e, t), true) } finally { setBusy(false); setModal(null) }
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
        <div className="grow"><div className="caps">{isNew ? t('hr.cand.capsNew') : t('hr.cand.caps')}</div><h3>{isNew ? t('hr.cand.titleNew') : t('hr.cand.title')}</h3></div>
        {lookup?.flagged && <Pill tone="danger" dot>{t('hr.cand.flagged')}</Pill>}
        {!lookup?.flagged && lookup?.candidates?.some((c) => c.id !== data?.candidate_id) && <Pill tone="human" dot>{t('hr.cand.before')}</Pill>}
      </div>
      <div className="grid-3">
        <Field label={t('hr.cand.name')}><input className="input" value={f.name} onChange={set('name')} placeholder="Nguyen Van A" /></Field>
        <Field label={t('hr.cand.email')}><input className="input mono" value={f.email} onChange={set('email')} placeholder="a@example.com" /></Field>
        <Field label={t('hr.cand.phone')}><input className="input mono" value={f.phone} onChange={set('phone')} placeholder="0912 345 678" /></Field>
      </div>
      <div className="grid-3 mt-16">
        <Field label={t('hr.cand.position')}><input className="input" value={f.position} onChange={set('position')} placeholder={t('hr.cand.positionPh')} /></Field>
        <Field label={t('hr.cand.language')}><Segmented value={f.language} onChange={(v) => setF((x) => ({ ...x, language: v }))} options={[['en', t('hr.cand.langEn')], ['vi', t('hr.cand.langVi')]]} /></Field>
        <div className="row" style={{ alignItems: 'flex-end', justifyContent: 'flex-end' }}>
          <Button variant="ghost" size="sm" onClick={() => setDocs((d) => !d)}>{docs ? '▾' : '▸'} {t('hr.cand.docs')}</Button>
          <Button variant="primary" loading={busy} disabled={!f.name.trim() || !f.position.trim() || (!f.email.trim() && !f.phone.trim()) || (!isNew && !dirty)} onClick={onSave}>{isNew ? t('hr.cand.saveCreate') : t('common.save')}</Button>
        </div>
      </div>
      {docs && (
        <div className="grid-2 mt-16">
          <div>
            <Field label={t('hr.cand.jd')}><textarea className="textarea" value={f.jd_text} onChange={set('jd_text')} /></Field>
            <LoadFromFile what={t('hr.cand.whatJd')} current={f.jd_text} onText={(t) => setF((x) => ({ ...x, jd_text: t }))} />
          </div>
          <div>
            <Field label={t('hr.cand.cv')}><textarea className="textarea" value={f.cv_text} onChange={set('cv_text')} /></Field>
            <LoadFromFile what={t('hr.cand.whatCv')} current={f.cv_text} onText={(t) => setF((x) => ({ ...x, cv_text: t }))} />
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
