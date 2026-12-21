// Candidate ranking of a position (/ranking?position=<key>, #90): HR's criteria, the full AI ranking with its evidence,
// and the A/B compare. A suggestion only: nothing here changes a profile. Logic in ranking.js; the backend is
// backend/app/recommend.py. Without a usable AI ranking the page lists the round scores (recommend.js rankByScores).
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { useHrEvents } from '../lib/events.js'
import { fmtTime } from '../lib/format.js'
import { Button, Card, LoadError, Modal, Pill, Switch, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { useCases } from './Dashboard.jsx'
import { NO_POSITION, positionsOf } from './metrics.js'
import { rankByScores } from './recommend.js'
import {
  COMPARE_API, CRITERIA_API, FLAGS, NOTE_CODES, RANKING_API, REFRESH_API, WARNINGS, WEIGHT_KEYS, filterMustHave,
  joinRanking, parseSchools, pct, points, sameCriteria, setWeight, snapWeights, visiblePicks, weightPct,
} from './ranking.js'

const POLL_MS = 20000 // while the backend says pending: a failed run sends no event
const PARTS = ['interview', 'oa', 'cv_fit']

export default function Ranking() {
  const { t, lang } = useT()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const { cases, error, retry } = useCases()
  const positions = useMemo(() => positionsOf(cases || []).filter((p) => p.key !== NO_POSITION), [cases])
  const position = params.get('position') || positions[0]?.key || ''
  const [res, setRes] = useState(null) // {ok: answer} | {err: detail}
  const seq = useRef(0) // only the latest request may answer (a slow one for the previous position is dropped)
  const load = useCallback(() => {
    if (!position) return
    const my = ++seq.current
    const put = (v) => { if (my === seq.current) setRes(v) }
    hr.get(`${RANKING_API}?position=${encodeURIComponent(position)}`)
      .then((r) => put({ ok: r }), (e) => put({ err: typeof e?.detail === 'string' ? e.detail : 'other' }))
  }, [position])
  useEffect(() => { setRes(null); load() }, [load])
  useHrEvents((e) => { if (e.type === 'recommendations_ready' && e.position === position) load() })
  const pending = res?.ok?.pending || res?.err === 'recommendations_pending'
  useEffect(() => {
    if (!pending) return undefined
    const id = setInterval(load, POLL_MS)
    return () => clearInterval(id)
  }, [pending, load])

  const refresh = () => hr.post(REFRESH_API, { position }).then(() => { toast(t('rank.refreshed')); load() }, (e) => toast(errText(e, t), true))

  if (!cases) return <div className="page">{error ? <LoadError message={error} onRetry={retry} /> : <div className="skeleton" style={{ height: 240 }} />}</div>
  return (
    <div className="page rank-page">
      <div className="page-head">
        <div className="grow">
          <Link to="/dashboard" className="small muted">← {t('rank.back')}</Link>
          <h1>{t('rank.title')}</h1>
        </div>
        {positions.length > 0 && (
          <select className="select dash-pos" aria-label={t('dash.positionFilter')} value={position}
            onChange={(e) => setParams({ position: e.target.value }, { replace: true })}>
            {positions.map((p) => <option key={p.key} value={p.key}>{p.label.trim()}</option>)}
          </select>
        )}
        {position && <Button size="sm" onClick={refresh}>{t('rank.refresh')}</Button>}
      </div>
      {!position ? <p className="muted">{t('rank.noPositions')}</p> : (
        <div className="dash-split">
          {!res ? <div className="skeleton" style={{ height: 240 }} />
            : res.ok ? <RankingCard res={res.ok} cases={cases} position={position} lang={lang} />
              : <ScoreList cases={cases} position={position} code={res.err} />}
          <CriteriaCard key={position} position={position} onSaved={load} />
        </div>
      )}
    </div>
  )
}

function ScoreList({ cases, position, code }) {
  const { t } = useT()
  const items = rankByScores(cases, position, 200)
  return (
    <Card title={t('rank.byScoresTitle')}>
      <p className="small muted mb-16">{t(`rank.note.${NOTE_CODES.includes(code) ? code : 'other'}`)}</p>
      {items.length === 0 ? <p className="muted small">{t('rank.empty')}</p> : (
        <ol className="top-list">
          {items.map((it, i) => (
            <li key={it.case_id}>
              <span className="top-rank num">{i + 1}</span>
              <div className="grow">
                <Link to={`/interviews/${it.case_id}`} className="name">{it.name}</Link>
                <div className="small muted num">{it.phase_scores.map((p) => `P${p.order} ${p.score}`).join(' · ')}</div>
              </div>
              <b className="top-score num">{it.score}</b>
            </li>
          ))}
        </ol>
      )}
    </Card>
  )
}

function RankingCard({ res, cases, position, lang }) {
  const { t } = useT()
  const [onlyMeets, setOnlyMeets] = useState(false)
  const [open, setOpen] = useState(null)
  const [picked, setPicked] = useState([])
  const [comparing, setComparing] = useState(false)
  const all = useMemo(() => joinRanking(res, cases), [res, cases])
  const items = filterMustHave(all, onlyMeets)
  const meta = res.meta || {}
  const school = !!meta.school_applied
  const picks = visiblePicks(picked, items)
  const toggle = (id) => setPicked(picks.includes(id) ? picks.filter((x) => x !== id) : [...picks.slice(-1), id])
  const nameOf = (id) => all.find((i) => i.case_id === id)?.name || ''
  return (
    <Card title={t('rank.aiTitle')} actions={(meta.must_have || []).length > 0 && <Switch checked={onlyMeets} onChange={setOnlyMeets} label={t('rank.onlyMeets')} />}>
      <div className="col gap-8 mb-16">
        <p className="small muted">
          {t('rank.byAi', { time: fmtTime(res.computed_at, lang) })}
          {res.pending && <> <Pill tone="ai" dot live>{t('rank.pending')}</Pill></>}
        </p>
        {res.criteria_changed && <p className="small rank-warn">{t(res.pending ? 'rank.criteriaChanged' : 'rank.criteriaChangedIdle')}</p>}
        {(meta.must_have || []).length > 0 && ['request', 'jd'].includes(meta.must_have_source) && (
          <p className="small muted">{t('rank.mustHave', { src: t(`rank.mustHaveSrc.${meta.must_have_source}`), list: meta.must_have.join(', ') })}</p>
        )}
        {(meta.warnings || []).filter((w) => WARNINGS.includes(w)).map((w) => <p key={w} className="small rank-warn">{t(`rank.warn.${w}`)}</p>)}
      </div>
      <div className="row wrap gap-8 mb-8">
        <span className="small muted grow">{t('rank.compare.pick')}</span>
        <Button size="sm" variant="primary" disabled={picks.length !== 2} onClick={() => setComparing(true)}>{t('rank.compare.btn')}</Button>
      </div>
      <div className="table-wrap">
        <table className="table rank-table">
          <thead>
            <tr><th aria-label={t('rank.compare.btn')} /><th>{t('rank.col.rank')}</th><th>{t('rank.col.candidate')}</th><th className="r">{t('rank.col.score')}</th><th>{t('rank.col.why')}</th></tr>
          </thead>
          <tbody>
            {items.map((it) => (
              <Fragment key={it.case_id}>
                <tr className={`rank-row ${open === it.case_id ? 'open' : ''} ${it.meets_must_have === false ? 'dim' : ''}`}>
                  <td><input type="checkbox" checked={picks.includes(it.case_id)} onChange={() => toggle(it.case_id)} aria-label={t('rank.compare.select', { name: it.name })} /></td>
                  <td className="num muted">{it.rank}</td>
                  <td>
                    <Link to={`/interviews/${it.case_id}`} className="name">{it.name}</Link>
                    <div className="rank-chips">
                      {it.flags.filter((f) => FLAGS.includes(f)).map((f) => <Pill key={f} tone="dim">{t(`rank.flag.${f}`)}</Pill>)}
                      {it.missing_must_have.length > 0 && <Pill tone="danger">{t('rank.missing', { list: it.missing_must_have.join(', ') })}</Pill>}
                      {it.near_tie_names.length > 0 && <Pill>≈ {t('rank.nearTie', { names: it.near_tie_names.join(', ') })}</Pill>}
                      {school && points(it.components.school_boost) > 0 && <Pill tone="ai">{t('rank.schoolBoost', { n: points(it.components.school_boost) })}</Pill>}
                    </div>
                  </td>
                  <td className="r num"><b>{it.score}</b></td>
                  <td>
                    <button type="button" className="link-btn rank-why" aria-expanded={open === it.case_id}
                      aria-label={t('rank.showDetails', { name: it.name })} onClick={() => setOpen(open === it.case_id ? null : it.case_id)}>
                      {it.explanation.one_line || '—'}
                    </button>
                  </td>
                </tr>
                {open === it.case_id && <tr className="rank-detail"><td /><td colSpan={4}><Detail it={it} /></td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {comparing && picks.length === 2 && <CompareModal position={position} a={picks[0]} b={picks[1]} nameOf={nameOf} onClose={() => setComparing(false)} />}
    </Card>
  )
}

function Parts({ c }) {
  const { t } = useT()
  return (
    <dl className="rank-parts">
      {PARTS.map((k) => (
        <Fragment key={k}>
          <dt>{t(`rank.part.${k}`)}</dt>
          <dd className="num">{pct(c?.[k]) ?? '—'}</dd>
        </Fragment>
      ))}
      {['school_boost', 'custom_boost'].filter((k) => points(c?.[k]) > 0).map((k) => (
        <Fragment key={k}><dt>{t(`rank.part.${k}`)}</dt><dd className="num">+{points(c[k])}</dd></Fragment>
      ))}
    </dl>
  )
}

function Detail({ it }) {
  const { t } = useT()
  const skills = it.cv_fit?.skills || []
  return (
    <div className="rank-detail-body">
      <Parts c={it.components} />
      {it.explanation.details.length > 0 && <ul className="top-reasons small">{it.explanation.details.map((d, i) => <li key={i}>{d}</li>)}</ul>}
      <div>
        <div className="small muted mb-8">{t('rank.evidence')}</div>
        {skills.length === 0 ? <p className="small muted">{t('rank.noEvidence')}</p> : (
          <ul className="rank-skills">
            {skills.map((s) => (
              <li key={s.skill}>
                <b>{s.skill}</b> <span className={`small rank-skill ${s.status}`}>{t(`rank.skill.${s.status}`)}</span>
                {s.quote && <q className="small">{s.quote}</q>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}

function CompareModal({ position, a, b, nameOf, onClose }) {
  const { t } = useT()
  const [r, setR] = useState(null)
  const [err, setErr] = useState(null)
  useEffect(() => {
    let live = true
    hr.post(COMPARE_API, { position, case_a: a, case_b: b }).then((x) => live && setR(x), (e) => live && setErr(errText(e, t)))
    return () => { live = false }
  }, [position, a, b]) // eslint-disable-line react-hooks/exhaustive-deps
  const side = (k, id) => (
    <div className={`rank-side ${r.winner === k.toUpperCase() ? 'win' : ''}`}>
      <h4>{nameOf(id)}</h4>
      <Parts c={r.components?.[k]} />
      <div className="rank-chips">
        {(r.flags?.[k] || []).filter((f) => FLAGS.includes(f)).map((f) => <Pill key={f} tone="dim">{t(`rank.flag.${f}`)}</Pill>)}
        {(r.missing_must_have?.[k] || []).length > 0 && <Pill tone="danger">{t('rank.missing', { list: r.missing_must_have[k].join(', ') })}</Pill>}
      </div>
    </div>
  )
  return (
    <Modal title={t('rank.compare.title')} onClose={onClose} wide>
      {err ? <p className="small rank-warn">{err}</p> : !r ? <p className="small muted">{t('rank.compare.running')}</p> : (
        <div className="col gap-16">
          <p><b>{r.winner === 'tie' ? t('rank.compare.tie') : t('rank.compare.winner', { name: nameOf(r.winner === 'A' ? a : b) })}</b>
            <span className="small muted"> · {t(`rank.compare.confidence.${r.confidence}`)}</span></p>
          <div className="grid-2">{side('a', a)}{side('b', b)}</div>
          {r.reasons.length > 0 && (
            <div><div className="small muted mb-8">{t('rank.compare.reasons')}</div><ul className="top-reasons">{r.reasons.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
          )}
          <p className="small muted-2">{t('rank.compare.note')}</p>
        </div>
      )}
    </Modal>
  )
}

function CriteriaCard({ position, onSaved }) {
  const { t, lang } = useT()
  const toast = useToast()
  const [view, setView] = useState(null)
  const [draft, setDraft] = useState(null)
  const [schools, setSchools] = useState('')
  const [saving, setSaving] = useState(false)
  const [loadErr, setLoadErr] = useState(null)
  const live = useRef(true) // keyed by position: a save that answers after a switch is dropped
  useEffect(() => () => { live.current = false }, [])
  const take = (v) => { if (!live.current) return; setView(v); setDraft(v.criteria); setSchools(v.criteria.school.top_schools.join('\n')) }
  const fetchView = () => {
    setLoadErr(null)
    hr.get(`${CRITERIA_API}?position=${encodeURIComponent(position)}`).then(take, (e) => live.current && setLoadErr(errText(e, t)))
  }
  useEffect(fetchView, []) // eslint-disable-line react-hooks/exhaustive-deps
  if (loadErr) return <LoadError message={loadErr} onRetry={fetchView} />
  if (!view || !draft) return <div className="skeleton" style={{ height: 240 }} />
  const next = { ...draft, weights: snapWeights(draft.weights), school: { ...draft.school, top_schools: parseSchools(schools) } }
  const empty = (next.school.enabled && !next.school.top_schools.length) || (next.custom.enabled && !next.custom.text.trim())
  const dirty = !sameCriteria(next, view.criteria) && !empty
  const w = weightPct(draft.weights)
  const set = (part, patch) => setDraft((d) => ({ ...d, [part]: { ...d[part], ...patch } }))
  const save = () => {
    setSaving(true)
    hr.put(CRITERIA_API, { position, criteria: next })
      .then((v) => { if (!live.current) return; take(v); toast(t('rank.crit.saved')); onSaved() }, (e) => toast(errText(e, t), true))
      .finally(() => live.current && setSaving(false))
  }
  const reset = () => { setDraft(view.defaults); setSchools('') }
  const boost = (part) => (
    <label className="col gap-4 small">
      <span className="muted">{t('rank.crit.boost', { n: points(draft[part].boost) })}</span>
      <input type="range" min="0" max="20" step="1" value={points(draft[part].boost)} style={{ accentColor: 'var(--primary)' }}
        onChange={(e) => set(part, { boost: +e.target.value / 100 })} />
    </label>
  )
  return (
    <Card title={t('rank.crit.title')}>
      <div className="col gap-16">
        <div className="col gap-8">
          <span className="small muted">{t('rank.crit.weights')}</span>
          {WEIGHT_KEYS.map((k) => (
            <label key={k} className="col gap-4 small">
              <span className="row"><span className="grow">{t(`rank.part.${k}`)}</span><b className="num">{w[k]}%</b></span>
              <input type="range" min="0" max="100" step="5" value={w[k]} style={{ accentColor: 'var(--primary)' }}
                onChange={(e) => setDraft((d) => ({ ...d, weights: setWeight(d.weights, k, +e.target.value) }))} />
            </label>
          ))}
        </div>
        <div className="col gap-8">
          <Switch checked={draft.school.enabled} onChange={(v) => set('school', { enabled: v })} label={t('rank.crit.school')} />
          <span className="small muted-2">{t('rank.crit.schoolNote')}</span>
          {draft.school.enabled && (
            <>
              <textarea className="textarea" aria-label={t('rank.crit.schoolList')} placeholder={t('rank.crit.schoolList')} value={schools} onChange={(e) => setSchools(e.target.value)} />
              {boost('school')}
            </>
          )}
        </div>
        <div className="col gap-8">
          <Switch checked={draft.custom.enabled} onChange={(v) => set('custom', { enabled: v })} label={t('rank.crit.custom')} />
          {draft.custom.enabled && (
            <>
              <textarea className="textarea" maxLength={1000} aria-label={t('rank.crit.customText')} placeholder={t('rank.crit.customHint')}
                value={draft.custom.text} onChange={(e) => set('custom', { text: e.target.value })} />
              {boost('custom')}
            </>
          )}
        </div>
        <p className="small muted">{view.is_default ? t('rank.crit.default') : t('rank.crit.updated', { time: fmtTime(view.updated_at, lang), who: view.updated_by })}</p>
        <div className="row wrap gap-8">
          <Button size="sm" variant="primary" loading={saving} disabled={!dirty} onClick={save}>{t('rank.crit.save')}</Button>
          <Button size="sm" variant="ghost" disabled={sameCriteria(draft, view.defaults) && !schools} onClick={reset}>{t('rank.crit.reset')}</Button>
        </div>
      </div>
    </Card>
  )
}
