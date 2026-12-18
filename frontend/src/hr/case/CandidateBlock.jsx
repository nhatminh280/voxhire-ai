// Candidate + role block (SOW-08 §2) with the duplicate / prior-cheating check (SOW-01 §4).
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { errText, hr } from '../../lib/api.js'
import { initialForm } from '../../lib/forms.js'
import { normEmail, normPhone } from '../../lib/normalize.js'
import { DOC_ACCEPT, DOC_MAX_BYTES, DOC_MAX_CHARS, docErrorText, docKind } from '../../lib/docText.js'
import { afterSend, applyStaged, docView, fmtSize, KINDS, uploadName } from '../../lib/caseFiles.js'
import { fmtDate } from '../../lib/format.js'
import { Button, Field, Icon, Modal, Pill, Segmented, useConfirm, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'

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

// One JD / CV card (#45, kept files): drop or pick a PDF, DOCX or TXT. Its text is read in the browser into the form
// (the AI reads that) and the file is staged; Save uploads it and the case keeps it for HR to open again. A file whose
// text cannot be read (a scanned PDF) is still attached, and HR pastes the text. With no file HR can paste text too.
const KEEP_UNREAD = ['scanned', 'empty', 'encrypted'] // still a real CV / JD: kept, its text typed by hand

function DocCard({ label, what, text, onText, saved, staged, onStage, filesError }) {
  const toast = useToast()
  const { t, lang } = useT()
  const ask = useConfirm()
  const input = useRef(null)
  const [busy, setBusy] = useState(false)
  const [over, setOver] = useState(false)
  const [open, setOpen] = useState(false)
  const view = docView(saved, staged, text)
  const n = (x) => x.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-GB')

  const take = async (picked) => {
    if (!picked) return
    const kind = docKind(picked) // refused before asking to replace anything
    const bad = !kind ? 'unsupported' : kind === 'doc' ? 'old_word' : picked.size > DOC_MAX_BYTES ? 'too_large' : null
    if (bad) { toast(docErrorText(bad, t), true); return }
    const name = uploadName(picked.name, kind)
    const file = name === picked.name ? picked : new File([picked], name, { type: picked.type })
    if (text.trim() && !await ask({ title: t('hr.file.replace', { what, name: file.name }), confirmLabel: t('hr.ask.replace') })) return
    setBusy(true)
    try {
      const { readDocText } = await import('../../lib/readDoc.js')
      const { text: read, cut } = await readDocText(file)
      onText(read)
      onStage({ file })
      toast(t(cut ? 'hr.file.readCut' : 'hr.file.read', { what, name: file.name, chars: n(read.length), max: n(DOC_MAX_CHARS) }))
    } catch (err) {
      if (!err?.code) console.warn('reading the file failed', err) // a library error: the console keeps it for a bug report
      if (KEEP_UNREAD.includes(err?.code)) { onText(''); onStage({ file }); setOpen(true) }
      toast(docErrorText(err?.code, t), true)
    } finally {
      setBusy(false)
    }
  }
  const pick = (e) => { const file = e.target.files?.[0]; e.target.value = ''; take(file) } // the same file can be picked again
  const drop = (e) => { e.preventDefault(); setOver(false); take(e.dataTransfer.files?.[0]) }
  const remove = async () => {
    const title = view.mode === 'typed' ? t('hr.files.removeTextAsk', { what }) : t('hr.files.removeAsk', { what, name: view.name })
    if (!await ask({ title, confirmLabel: t('hr.files.remove'), tone: 'danger' })) return
    onText('')
    onStage(saved ? 'remove' : null)
    setOpen(false)
  }
  const chars = text.trim() ? t('hr.files.chars', { chars: n(text.length) }) : null

  return (
    <div className={`doc-card${over ? ' over' : ''}`} onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)} onDrop={drop}>
      <input ref={input} type="file" accept={DOC_ACCEPT} hidden onChange={pick} />
      <div className="row gap-8 mb-8"><span className="label">{label}</span>{busy && <span className="small muted">{t('common.loading')}</span>}</div>
      {view.mode === 'empty' && (
        <button type="button" className="doc-drop" disabled={busy} onClick={() => input.current?.click()}>
          <Icon name="report" size={18} />
          <span>{t('hr.files.drop', { what })}</span>
          <span className="small muted-2">{t('hr.files.hint')}</span>
        </button>
      )}
      {(view.mode === 'saved' || view.mode === 'staged') && (
        <div className="doc-file">
          <Icon name="report" size={18} />
          <div className="grow" style={{ minWidth: 0 }}>
            {view.mode === 'saved'
              ? <a className="doc-name" href={view.url} target="_blank" rel="noopener noreferrer" title={view.name}>{view.name}</a>
              : <span className="doc-name" title={view.name}>{view.name}</span>}
            <div className="small muted">
              {[fmtSize(view.size, lang), view.mode === 'saved' ? t('hr.files.uploaded', { date: fmtDate(view.uploaded_at, lang) }) : null, chars].filter(Boolean).join(' · ')}
              {view.mode === 'staged' && <> <Pill>{t('hr.files.unsaved')}</Pill></>}
            </div>
          </div>
        </div>
      )}
      {view.mode === 'typed' && <div className="doc-file"><Icon name="report" size={18} /><span className="small muted">{t('hr.files.typed', { chars: n(text.length) })}</span></div>}
      {view.mode !== 'empty' && !text.trim() && <div className="small warn-text mt-8">{t('hr.files.noText')}</div>}
      {filesError && <div className="small muted-2 mt-8">{t('hr.files.loadError')}</div>}
      <div className="row gap-8 mt-8 wrap">
        {view.mode === 'saved' && <a className="btn ghost sm" href={view.url} target="_blank" rel="noopener noreferrer"><Icon name="external" size={12} />{t('hr.files.open')}</a>}
        {view.mode !== 'empty' && <Button size="sm" variant="ghost" disabled={busy} onClick={() => input.current?.click()}>{view.mode === 'typed' ? t('hr.files.attach') : t('hr.files.replace')}</Button>}
        {view.mode !== 'empty' && <Button size="sm" variant="ghost" disabled={busy} onClick={remove}><Icon name="trash" size={12} />{t('hr.files.remove')}</Button>}
        <Button size="sm" variant="ghost" onClick={() => setOpen((o) => !o)}><Icon name={open ? 'chevronDown' : 'chevronRight'} size={12} />{view.mode === 'empty' ? t('hr.files.paste') : open ? t('hr.files.hideText') : t('hr.files.showText')}</Button>
      </div>
      {open && <textarea className="textarea mt-8" value={text} onChange={(e) => onText(e.target.value)} aria-label={label} />}
    </div>
  )
}

const NO_STAGED = { jd: null, cv: null }

export default function CandidateBlock({ data, onCreated, onSaved }) {
  const toast = useToast()
  const { t, lang } = useT()
  const isNew = !data
  const [f, setF] = useState(() => initialForm(data, lang))
  const [files, setFiles] = useState(NO_STAGED) // the kept files (GET /cases/{id}/files)
  const [filesError, setFilesError] = useState(false)
  const [staged, setStaged] = useState(NO_STAGED) // picked or removed, sent at Save
  const [busy, setBusy] = useState(false)
  const [modal, setModal] = useState(null)
  const seen = useRef(new Set())
  const lookup = useLookup(f.email, f.phone, data?.id)
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.value }))
  const staging = KINDS.some((k) => staged[k])
  const dirty = data && (staging || ['name', 'email', 'phone', 'position', 'language', 'jd_text', 'cv_text'].some((k) => (f[k] || '') !== ((k === 'name' ? data.candidate_name : k === 'email' ? data.candidate_email : k === 'phone' ? data.candidate_phone : data[k]) || '')))

  const loadFiles = (id) => hr.get(`/cases/${id}/files`).then((x) => { setFiles(x); setFilesError(false) }).catch(() => setFilesError(true))
  useEffect(() => { if (data?.id) loadFiles(data.id) }, [data?.id]) // eslint-disable-line

  // Uploads / removals after the case is saved. → the kinds that failed (kept staged, so Save retries them); a file
  // the server refuses is dropped with the server's reason
  const sendFiles = async (id) => {
    if (!staging) return []
    const sent = staged
    const { failed, refused } = await applyStaged(id, sent, hr)
    setStaged((s) => afterSend(s, sent, failed))
    refused.forEach(({ kind, error }) => toast(`${kind === 'jd' ? t('hr.cand.whatJd') : t('hr.cand.whatCv')}: ${errText(error, t)}`, true))
    return failed
  }
  const kindsText = (kinds) => kinds.map((k) => (k === 'jd' ? t('hr.cand.whatJd') : t('hr.cand.whatCv'))).join(', ')

  const create = async (extra = {}) => {
    setBusy(true)
    try {
      const body = { position: f.position, language: f.language, jd_text: f.jd_text || null, cv_text: f.cv_text || null, candidate: { name: f.name, email: f.email || null, phone: f.phone || null }, ...extra }
      const c = await hr.post('/cases', body)
      const failed = await sendFiles(c.id)
      if (failed.length) toast(t('hr.files.uploadFailedNew', { what: kindsText(failed) }), true)
      else toast(t('hr.cand.created'))
      onCreated(c)
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false); setModal(null) }
  }
  const save = async (extra = {}) => {
    setBusy(true)
    try {
      const c = await hr.put(`/cases/${data.id}`, { ...f, ...extra })
      const failed = await sendFiles(data.id)
      if (staging) loadFiles(data.id)
      if (failed.length) { toast(t('hr.files.uploadFailed', { what: kindsText(failed) }), true); onSaved(c, { keepOpen: true }) }
      else { onSaved(c); toast(t('hr.cand.saved')) }
    } catch (e) { toast(errText(e, t), true) } finally { setBusy(false); setModal(null) }
  }
  const onSave = () => {
    const key = `${normEmail(f.email)}|${normPhone(f.phone)}`
    if (lookup?.candidates?.length && !seen.current.has(key)) {
      const otherThanSelf = lookup.candidates.filter((c) => c.id !== data?.candidate_id)
      if (otherThanSelf.length) { seen.current.add(key); setModal({ ...lookup, candidates: otherThanSelf }); return }
    }
    isNew ? create() : save()
  }
  const card = (k) => (
    <DocCard label={k === 'jd' ? t('hr.cand.jd') : t('hr.cand.cv')} what={k === 'jd' ? t('hr.cand.whatJd') : t('hr.cand.whatCv')}
      text={f[`${k}_text`]} onText={(v) => setF((x) => ({ ...x, [`${k}_text`]: v }))}
      saved={files?.[k] || null} staged={staged[k]} onStage={(v) => setStaged((s) => ({ ...s, [k]: v }))} filesError={filesError} />
  )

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
      <div className="grid-2 mt-16">
        <Field label={t('hr.cand.position')}><input className="input" value={f.position} onChange={set('position')} placeholder={t('hr.cand.positionPh')} /></Field>
        <Field label={t('hr.cand.language')}><Segmented value={f.language} onChange={(v) => setF((x) => ({ ...x, language: v }))} options={[['en', t('hr.cand.langEn')], ['vi', t('hr.cand.langVi')]]} /></Field>
      </div>
      <div className="grid-2 mt-16" style={{ alignItems: 'start' }}>{card('jd')}{card('cv')}</div>
      <div className="row mt-16" style={{ justifyContent: 'flex-end' }}>
        <Button variant="primary" loading={busy} disabled={!f.name.trim() || !f.position.trim() || (!f.email.trim() && !f.phone.trim()) || (!isNew && !dirty)} onClick={onSave}>{isNew ? t('hr.cand.saveCreate') : t('common.save')}</Button>
      </div>
      {modal && (
        <DuplicateModal lookup={modal} onCancel={() => setModal(null)}
          onSame={(cid) => (isNew ? create({ candidate_id: cid }) : save({ relink_candidate_id: cid }))}
          onDifferent={(reason) => (isNew ? create({ override_reason: reason }) : save())} />
      )}
    </section>
  )
}
