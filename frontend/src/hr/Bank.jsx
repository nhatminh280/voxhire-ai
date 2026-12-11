// Bank (SOW-03 §3.1): browse / filter / preview as the candidate sees it; edit → draft → approve.
import { useEffect, useMemo, useState } from 'react'
import { errText, hr } from '../lib/api.js'
import { LANG_LABEL } from '../lib/format.js'
import { Button, Card, Empty, Field, Modal, Pill, Segmented, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { ProblemPreview } from './case/Editors.jsx'

function EditDialog({ p, onClose, onSaved }) {
  const toast = useToast()
  const { t } = useT()
  const [f, setF] = useState({ title: p.title, topic: p.topic, difficulty: p.difficulty, question: p.question, options: p.options, answer: p.answer, statement: p.statement })
  return (
    <Modal caps={t('hr.bank.editCaps')} title={p.title} onClose={onClose} wide
      footer={<><Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" onClick={async () => { try { await hr.put(`/bank/problems/${p.id}`, f); toast(t('hr.bank.draftSaved')); onSaved() } catch (e) { toast(errText(e, t), true) } }}>{t('hr.bank.saveDraft')}</Button></>}>
      <div className="col gap-12">
        <div className="grid-3">
          <Field label={t('hr.bank.fTitle')}><input className="input" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></Field>
          <Field label={t('hr.bank.fTopic')}><input className="input" value={f.topic} onChange={(e) => setF({ ...f, topic: e.target.value })} /></Field>
          <Field label={t('hr.bank.fDifficulty')}><Segmented value={f.difficulty} onChange={(v) => setF({ ...f, difficulty: v })} options={[['easy', t('hr.difficulty.easy')], ['medium', t('hr.difficulty.medium')], ['hard', t('hr.difficulty.hard')]]} /></Field>
        </div>
        {p.kind === 'quiz' ? <>
          <Field label={t('hr.bank.fQuestion')}><textarea className="textarea" value={f.question} onChange={(e) => setF({ ...f, question: e.target.value })} /></Field>
          {f.options.map((o, i) => (
            <div key={i} className="row"><input type="radio" checked={f.answer === i} onChange={() => setF({ ...f, answer: i })} style={{ accentColor: 'var(--primary)' }} /><input className="input" value={o} onChange={(e) => setF({ ...f, options: f.options.map((x, j) => (j === i ? e.target.value : x)) })} /></div>
          ))}
        </> : <Field label={t('hr.bank.fStatement')}><textarea className="textarea" style={{ minHeight: 260 }} value={f.statement} onChange={(e) => setF({ ...f, statement: e.target.value })} /></Field>}
      </div>
    </Modal>
  )
}

export default function Bank() {
  const toast = useToast()
  const { t } = useT()
  const [kind, setKind] = useState('dsa')
  const [status, setStatus] = useState('approved')
  const [items, setItems] = useState(null)
  const [sets, setSets] = useState([])
  const [q, setQ] = useState('')
  const [preview, setPreview] = useState(null)
  const [edit, setEdit] = useState(null)
  const load = () => { setItems(null); hr.get(`/bank/problems?kind=${kind === 'sets' ? 'quiz' : kind}&status=${status}`).then(setItems).catch((e) => toast(errText(e, t), true)) }
  useEffect(load, [kind, status]) // eslint-disable-line
  useEffect(() => { hr.get('/bank/sets').then(setSets) }, [])
  const shown = useMemo(() => (items || []).filter((p) => !q || `${p.title} ${p.topic}`.toLowerCase().includes(q.toLowerCase())), [items, q])
  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><div className="caps">{t('hr.bank.caps')}</div><h1>{t('nav.bank')}</h1><div className="muted small">{t('hr.bank.intro')}</div></div>
        <input className="input" style={{ width: 240 }} placeholder={t('hr.bank.filter')} value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="row mb-16 wrap">
        <Segmented value={kind} onChange={setKind} options={[['dsa', t('hr.bank.kCoding')], ['quiz', t('hr.bank.kQuiz')], ['sets', t('hr.bank.kSets')]]} />
        {kind !== 'sets' && <Segmented value={status} onChange={setStatus} options={[['approved', t('hr.bank.sApproved')], ['draft', t('hr.bank.sDraft')], ['retired', t('hr.bank.sRetired')]]} />}
      </div>
      {kind === 'sets' ? (
        <div className="grid-2">{sets.map((s) => (
          <Card key={s.id} caps={t('hr.bank.setCaps', { language: s.language, n: s.questions.length })} title={s.name}>
            <ol className="small" style={{ paddingLeft: 18, margin: 0 }}>{s.questions.map((x) => <li key={x.id || x.text} className="mb-8">{x.text} <Pill tone={x.tag === 'behavioral' ? 'human' : 'ai'}>{t(`hr.tag.${x.tag}`)}</Pill></li>)}</ol>
          </Card>))}</div>
      ) : !items ? <div className="skeleton" style={{ height: 200 }} /> : shown.length === 0 ? <Empty>{t('hr.bank.empty')}</Empty> : (
        <div className="rows">{shown.map((p) => (
          <div key={p.ref} className="list-row" style={{ gridTemplateColumns: '2.4fr 1fr 1fr 2fr auto' }}>
            <div><div style={{ color: 'var(--text)', fontWeight: 600 }}>{p.title}</div><div className="label-mono-sm muted-2">{p.ref}</div></div>
            <Pill>{p.topic}</Pill>
            <Pill tone={p.difficulty === 'hard' ? 'danger' : p.difficulty === 'medium' ? 'human' : 'ok'}>{t(`hr.difficulty.${p.difficulty}`)}</Pill>
            <div className="row wrap gap-4">{p.kind === 'dsa' ? p.languages.map((l) => <Pill key={l} tone="ai">{LANG_LABEL[l]}</Pill>) : <Pill>{p.language}</Pill>}</div>
            <div className="row gap-4">
              <Button size="sm" variant="ghost" onClick={() => setPreview(p)}>{t('hr.bank.preview')}</Button>
              {p.status === 'approved' && <Button size="sm" variant="ghost" onClick={() => setEdit(p)}>{t('hr.bank.edit')}</Button>}
              {p.status === 'draft' && <Button size="sm" variant="primary" onClick={async () => { try { await hr.post(`/bank/problems/${p.ref}/approve`); toast(t('hr.bank.approved')); load() } catch (e) { toast(errText(e, t), true) } }}>{t('hr.bank.approve')}</Button>}
            </div>
          </div>))}</div>
      )}
      {preview && <ProblemPreview p={preview} onClose={() => setPreview(null)} />}
      {edit && <EditDialog p={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); setStatus('draft') }} />}
    </div>
  )
}
