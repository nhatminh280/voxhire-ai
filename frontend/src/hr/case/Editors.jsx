// Per-phase content editors: OA picker (SOW-03 §8), screening designer (SOW-05 §2), interview note (SOW-06).
import { useEffect, useMemo, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { errText, hr } from '../../lib/api.js'
import { changeTag, existingTexts, requestSuggestion } from '../../lib/suggest.js'
import { MAX_FACTS, factCount, factsToText, textToFacts } from '../../lib/closingFacts.js'
import { LANG_LABEL } from '../../lib/format.js'
import { Button, Field, Modal, NumberStepper, Pill, Segmented, Switch, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'

const ALL_LANGS = ['python', 'javascript', 'java', 'cpp']

export function ProblemPreview({ p, onClose }) {
  const { t } = useT()
  return (
    <Modal caps={t(p.kind === 'quiz' ? 'hr.preview.capsQuiz' : 'hr.preview.capsCoding')} title={p.title} onClose={onClose} wide>
      <div className="row gap-8 mb-16"><Pill>{p.topic}</Pill><Pill>{t(`hr.difficulty.${p.difficulty}`)}</Pill>{p.kind === 'dsa' && p.languages.map((l) => <Pill key={l} tone="ai">{LANG_LABEL[l]}</Pill>)}</div>
      {p.kind === 'quiz' ? (
        <div className="col gap-8">
          <div className="md"><Markdown remarkPlugins={[remarkGfm]}>{p.question}</Markdown></div>
          {p.options.map((o, i) => <div key={i} className={`option ${i === p.answer ? 'on' : ''}`}><span className="radio" /><span>{o}</span>{i === p.answer && <span className="right caps ok-text">{t('hr.preview.answer')}</span>}</div>)}
          {p.explanation && <div className="alert small"><span className="caps">{t('hr.preview.why')}</span><span>{p.explanation}</span></div>}
        </div>
      ) : (
        <div className="col gap-16">
          <div className="md"><Markdown remarkPlugins={[remarkGfm]}>{p.statement}</Markdown></div>
          <div className="label-mono-sm muted">{t('hr.preview.tests', { tests: p.test_count, hidden: p.hidden_count, min: p.est_minutes })}</div>
        </div>
      )}
    </Modal>
  )
}

function Picker({ kind, selected, onToggle, disabled }) {
  const { t } = useT()
  const [items, setItems] = useState([])
  const [topic, setTopic] = useState('')
  const [diff, setDiff] = useState('')
  const [preview, setPreview] = useState(null)
  useEffect(() => { hr.get(`/bank/problems?kind=${kind}`).then(setItems).catch(() => {}) }, [kind])
  const topics = useMemo(() => [...new Set(items.map((i) => i.topic))].sort(), [items])
  const shown = items.filter((i) => (!topic || i.topic === topic) && (!diff || i.difficulty === diff))
  return (
    <div className="cradle">
      <div className="row mb-8 wrap">
        <select className="select" style={{ width: 160, height: 32 }} value={topic} onChange={(e) => setTopic(e.target.value)}><option value="">{t('hr.picker.allTopics')}</option>{topics.map((t) => <option key={t}>{t}</option>)}</select>
        <select className="select" style={{ width: 130, height: 32 }} value={diff} onChange={(e) => setDiff(e.target.value)}><option value="">{t('hr.picker.anyLevel')}</option>{['easy', 'medium', 'hard'].map((d) => <option key={d} value={d}>{t(`hr.difficulty.${d}`)}</option>)}</select>
        <span className="right label-mono-sm muted">{t('hr.picker.selected', { n: selected.length })}</span>
      </div>
      <div className="col gap-4" style={{ maxHeight: 260, overflow: 'auto' }}>
        {shown.map((p) => {
          const on = selected.includes(p.ref) || selected.some((r) => r.split('@')[0] === p.id)
          return (
            <div key={p.ref} className="row" style={{ padding: '6px 8px', borderRadius: 8, background: on ? 'var(--primary-soft)' : 'transparent' }}>
              <label className="check grow" style={{ minWidth: 0 }}>
                <input type="checkbox" checked={on} disabled={disabled} onChange={() => onToggle(p.ref, on)} />
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p.title}</span>
              </label>
              <Pill tone="dim">{p.topic}</Pill><Pill tone="dim">{t(`hr.difficulty.${p.difficulty}`)}</Pill>
              <span className="label-mono-sm muted-2" style={{ width: 52, textAlign: 'right' }}>{kind === 'quiz' ? `${p.est_seconds}s` : `${p.est_minutes}m`}</span>
              <button className="btn ghost sm" onClick={() => setPreview(p)}>{t('hr.bank.preview')}</button>
            </div>
          )
        })}
      </div>
      {preview && <ProblemPreview p={preview} onClose={() => setPreview(null)} />}
    </div>
  )
}

export function OaEditor({ structure, onChange, disabled }) {
  const { t } = useT()
  const oa = structure.oa || {}
  const set = (k, v) => onChange({ ...structure, oa: { ...oa, [k]: v } })
  const toggle = (k) => (ref, on) => set(k, on ? (oa[k] || []).filter((r) => r.split('@')[0] !== ref.split('@')[0]) : [...(oa[k] || []), ref])
  const w = oa.weights || { quiz: 40, coding: 60 }
  const langs = oa.languages || ALL_LANGS
  return (
    <div className="col gap-16">
      <div className="grid-2">
        <div className="col gap-8">
          <div className="row"><span className="caps grow">{t('hr.oa.quizItems')}</span><span className="label-mono-sm muted">{t('hr.oa.minutes')}</span><NumberStepper value={oa.quiz_minutes ?? 15} min={0} max={90} disabled={disabled} onChange={(v) => set('quiz_minutes', v)} /></div>
          <Picker kind="quiz" selected={oa.quiz || []} onToggle={toggle('quiz')} disabled={disabled} />
        </div>
        <div className="col gap-8">
          <div className="row"><span className="caps grow">{t('hr.oa.codingTasks')}</span><span className="label-mono-sm muted">{t('hr.oa.minutes')}</span><NumberStepper value={oa.coding_minutes ?? 45} min={0} max={180} disabled={disabled} onChange={(v) => set('coding_minutes', v)} /></div>
          <Picker kind="dsa" selected={oa.coding || []} onToggle={toggle('coding')} disabled={disabled} />
        </div>
      </div>
      <div className="grid-3">
        <Field label={t('hr.oa.weights', { quiz: w.quiz, coding: w.coding })}>
          <input type="range" min="0" max="100" step="5" value={w.quiz} disabled={disabled} style={{ accentColor: 'var(--primary)' }} onChange={(e) => set('weights', { quiz: +e.target.value, coding: 100 - e.target.value })} />
        </Field>
        <Field label={t('hr.oa.languages')}>
          <div className="row wrap gap-8">{ALL_LANGS.map((l) => (
            <label key={l} className="check small"><input type="checkbox" disabled={disabled} checked={langs.includes(l)} onChange={() => set('languages', langs.includes(l) ? langs.filter((x) => x !== l) : [...langs, l])} />{LANG_LABEL[l]}</label>
          ))}</div>
        </Field>
        <ProctoringField structure={structure} onChange={onChange} disabled={disabled} />
      </div>
    </div>
  )
}

export function ProctoringField({ structure, onChange, disabled }) {
  const { t } = useT()
  return (
    <Field label={t('hr.proctoring.label')} hint={t('hr.proctoring.hint')}>
      <Segmented value={structure.proctoring || 'standard'} disabled={disabled} onChange={(v) => onChange({ ...structure, proctoring: v })} options={[['standard', t('hr.proctoring.standard')], ['strict', t('hr.proctoring.strict')], ['off', t('hr.proctoring.off')]]} />
    </Field>
  )
}

const blankQ = () => ({ id: `q${Date.now().toString(36)}`, text: '', tag: 'qa', expected: '', must_ask: true, followup: 'auto', est_minutes: 3 })

export function ScreeningEditor({ structure, onChange, disabled, mode, language, proctoring = false, sid }) {
  const sc = structure.screening || { questions: [], followups_max: 3 }
  const [sets, setSets] = useState([])
  const [open, setOpen] = useState(null)
  const [suggesting, setSuggesting] = useState(false)
  const toast = useToast()
  const { t } = useT()
  // The reply can take ~40 s: read the CURRENT props when it lands, not the ones captured at click time.
  const latest = useRef({})
  latest.current = { structure, onChange, disabled, sid }
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => { hr.get('/bank/sets').then(setSets).catch(() => {}) }, [])
  const set = (patch) => onChange({ ...structure, screening: { ...sc, ...patch } })
  const setQ = (i, patch) => set({ questions: sc.questions.map((q, j) => (j === i ? { ...q, ...patch } : q)) })
  const move = (i, d) => { const qs = [...sc.questions]; const [x] = qs.splice(i, 1); qs.splice(i + d, 0, x); set({ questions: qs }) }
  // "AI suggest": the server sees every question in the editor (saved or not) so it does not repeat them.
  const suggest = async () => {
    setSuggesting(true)
    try {
      const out = await requestSuggestion({
        sid,
        existing: existingTexts(sc.questions),
        post: (id, existing) => hr.post(`/sessions/${id}/suggest-questions`, { existing }),
        getNow: () => latest.current,
        isAlive: () => alive.current,
      })
      if (out.kind === 'locked') toast(t('hr.screening.locked'))
      else if (out.kind === 'added') { out.onChange(out.structure); setOpen(out.openIndex) }
    } catch (e) {
      if (alive.current) {
        // 422 need_jd_or_cv / 409 carry a code with an errors.<code> text; anything else is the generic failure
        toast(e?.status === 409 || e?.status === 422 ? errText(e, t) : t('hr.screening.suggestFailed'), true)
      }
    } finally { if (alive.current) setSuggesting(false) }
  }
  const total = sc.questions.reduce((n, q) => n + (+q.est_minutes || 0), 0)
  return (
    <div className="col gap-16">
      {proctoring && (  // Phase 2 is proctored while the backend allows it (#29): the same profiles as Phase 1/3
        <div className="grid-2">
          <ProctoringField structure={structure} onChange={onChange} disabled={disabled} />
          <div className="cradle small muted">{t('hr.screening.noGaze')}</div>
        </div>
      )}
      <div className="row wrap">
        <span className="caps grow">{t('hr.screening.questions', { n: sc.questions.length, min: total })}</span>
        {mode === 'ai_led' && <span className="row gap-8 small muted">{t('hr.screening.followups')} <NumberStepper value={sc.followups_max ?? 3} min={0} max={5} disabled={disabled} onChange={(v) => set({ followups_max: v })} /></span>}
        <select className="select" style={{ width: 230, height: 32 }} disabled={disabled} value="" onChange={(e) => { const s = sets.find((x) => x.id === e.target.value); if (s) set({ questions: s.questions.map((q, i) => ({ ...blankQ(), ...q, id: q.id || `q${i + 1}` })), source_set: s.id }) }}>
          <option value="">{t('hr.screening.loadSet')}</option>
          {sets.filter((s) => s.language === language).concat(sets.filter((s) => s.language !== language)).map((s) => <option key={s.id} value={s.id}>{s.name} ({s.language})</option>)}
        </select>
        <Button size="sm" disabled={disabled || suggesting || !sid} onClick={suggest}>{suggesting ? t('hr.screening.suggesting') : t('hr.screening.suggest')}</Button>
        <Button size="sm" disabled={disabled} onClick={() => { set({ questions: [...sc.questions, blankQ()] }); setOpen(sc.questions.length) }}>{t('hr.screening.add')}</Button>
      </div>
      <div className="col gap-8">
        {sc.questions.map((q, i) => (
          <div key={q.id} className="cradle">
            <div className="row">
              <span className="label-mono muted" style={{ width: 24 }}>{i + 1}.</span>
              <input className="input grow" value={q.text} disabled={disabled} placeholder={t('hr.screening.qPlaceholder')} onChange={(e) => setQ(i, { text: e.target.value })} />
              <Segmented value={q.tag} disabled={disabled} onChange={(v) => set({ questions: sc.questions.map((q, j) => (j === i ? changeTag(q, v) : q)) })} options={[['qa', t('hr.tag.qa')], ['behavioral', t('hr.tag.behavioral')]]} />
              <button className="btn ghost icon" onClick={() => setOpen(open === i ? null : i)} title={t('hr.screening.details')}>{open === i ? '▾' : '▸'}</button>
              {!disabled && <>
                <button className="btn ghost icon" disabled={i === 0} onClick={() => move(i, -1)} title={t('hr.screening.up')}>↑</button>
                <button className="btn ghost icon" onClick={() => set({ questions: sc.questions.filter((_, j) => j !== i) })} title={t('hr.screening.remove')}>✕</button>
              </>}
            </div>
            {open === i && (
              <div className="grid-2 mt-16">
                <Field label={t('hr.screening.expected')}><textarea className="textarea" value={q.expected || ''} disabled={disabled} onChange={(e) => setQ(i, { expected: e.target.value })} /></Field>
                <div className="col gap-16">
                  <div className="row gap-16 wrap">
                    <Switch checked={q.must_ask} disabled={disabled} onChange={(v) => setQ(i, { must_ask: v })} label={t('hr.screening.mustAsk')} />
                    {mode === 'ai_led' && <Switch checked={q.followup !== 'off'} disabled={disabled} onChange={(v) => setQ(i, { followup: v ? 'auto' : 'off' })} label={t('hr.screening.aiFollowUp')} />}
                  </div>
                  <Field label={t('hr.screening.estMinutes')}><NumberStepper value={+q.est_minutes || 3} min={1} max={20} disabled={disabled} onChange={(v) => setQ(i, { est_minutes: v })} /></Field>
                </div>
              </div>
            )}
          </div>
        ))}
        {sc.questions.length === 0 && <div className="cradle muted small">{t('hr.screening.none')}</div>}
      </div>
      {mode === 'ai_led' && (  // #70 B2: what the AI may say when the candidate asks about the company
        <Field label={t('hr.screening.facts', { n: factCount(sc.closing_facts), max: MAX_FACTS })} hint={t('hr.screening.factsHint')}>
          <textarea className="textarea" value={factsToText(sc.closing_facts)} disabled={disabled} placeholder={t('hr.screening.factsPlaceholder')}
            onChange={(e) => set({ closing_facts: textToFacts(e.target.value) })} />
        </Field>
      )}
    </div>
  )
}

export function InterviewInfo({ structure, onChange, disabled }) {
  const { t } = useT()
  return (
    <div className="grid-2">
      <div className="cradle small muted">
        <b style={{ color: 'var(--text)' }}>{t('hr.interview.noSetup')}</b> {t('hr.interview.panel')} <span className="pill human">{t('hr.tag.qa')}</span> {t('hr.interview.and')} <span className="pill ai">{t('hr.interview.coding')}</span>{t('hr.interview.station1')} <b>{t('hr.interview.station')}</b> {t('hr.interview.station2')}
      </div>
      <ProctoringField structure={structure} onChange={onChange} disabled={disabled} />
    </div>
  )
}
