// The panels of the HR overview. Each one renders figures already computed by src/hr/metrics.js / recommend.js;
// none fetches the case list itself (Dashboard.jsx does, once).
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { hr } from '../../lib/api.js'
import { fmtTime } from '../../lib/format.js'
import { Card } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'
import { isInProgress, NEED_CODES, NO_POSITION, positionsOf } from '../metrics.js'
import { topCandidates } from '../recommend.js'
import { fmtDays, fmtDelta, fmtNum, fmtPct } from './fmt.js'

const ROUND_TYPE = { 1: 'oa', 2: 'screening', 3: 'interview' }

export function NeedsYou({ counts }) {
  const { t } = useT()
  const items = NEED_CODES.filter((k) => counts[k] > 0)
  return (
    <section className="needs" aria-label={t('dash.needs.title')}>
      <span className="needs-title">{t('dash.needs.title')}</span>
      {items.length
        ? items.map((k) => (
          <Link key={k} to={`/interviews?need=${k}`} className="needs-item">
            <b className="num">{counts[k]}</b>{t(`dash.needs.${k}`, { n: counts[k] })}
          </Link>
        ))
        : <span className="muted">{t('dash.needs.none')}</span>}
    </section>
  )
}

function Stat({ label, value, sub }) {
  return (
    <div className="card stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value num">{value}</div>
      <div className="stat-sub small muted">{sub || '\u00a0'}</div>
    </div>
  )
}

export function KpiRow({ k, period }) {
  const { t, lang } = useT()
  const vs = (cur, prev) => { const d = fmtDelta(cur, prev); return d && t('dash.kpi.vsPrev', { d, n: period }) }
  return (
    <div className="dash-grid">
      <Stat label={t('dash.kpi.new')} value={k.newCount} sub={vs(k.newCount, k.newPrev)} />
      <Stat label={t('dash.kpi.inProgress')} value={k.inProgress} sub={k.drafts ? t('dash.kpi.drafts', { n: k.drafts }) : null} />
      <Stat label={t('dash.kpi.hired')} value={k.hired}
        sub={k.hired + k.rejected ? t('dash.kpi.hireRate', { pct: fmtPct(k.offerRate), r: k.rejected }) : vs(k.hired, k.hiredPrev)} />
      <Stat label={t('dash.kpi.days')} value={k.medianDaysToDecision === null ? '—' : t('dash.kpi.daysValue', { d: fmtDays(k.medianDaysToDecision, lang) })}
        sub={k.medianDaysToDecision === null ? t('dash.kpi.daysFew') : t('dash.kpi.daysSub')} />
    </div>
  )
}

export function Funnel({ f, period }) {
  const { t, lang } = useT()
  const base = Math.max(1, ...f.rounds.map((r) => r.entered))
  return (
    <Card title={t('dash.funnel.title')} className="funnel-card">
      <p className="small muted funnel-sub">{period === 'all' ? t('dash.funnel.subAll', { n: f.cohort }) : t('dash.funnel.sub', { n: f.cohort, days: period })}</p>
      <div className="funnel">
        {f.rounds.map((r) => {
          const counts = t('dash.funnel.counts', { entered: r.entered, passed: r.passed, failed: r.failed, waiting: r.waiting })
          const part = (n) => `${r.entered ? (100 * n) / r.entered : 0}%`
          const notes = [r.skipped && t('dash.funnel.skipped', { n: r.skipped }), r.canceled && t('dash.funnel.canceled', { n: r.canceled })].filter(Boolean)
          return (
            <div className="funnel-row" key={r.order}>
              <div className="funnel-name"><span className="small muted">{t('dash.funnel.round', { n: r.order })}</span><b>{t(`phase.${r.type}`)}</b></div>
              <div className="funnel-track" role="img" aria-label={`${t(`phase.${r.type}`)}: ${counts}`}>
                <div className="funnel-bar" style={{ width: `${(100 * r.entered) / base}%` }}>
                  <i className="pass" style={{ width: part(r.passed) }} /><i className="fail" style={{ width: part(r.failed) }} /><i className="wait" style={{ width: part(r.waiting) }} />
                </div>
              </div>
              <div className="funnel-counts small">
                <span className="num">{counts}</span>
                {notes.length > 0 && <span className="muted-2">{notes.join(' · ')}</span>}
              </div>
              <div className="funnel-rate">
                <b className="num">{fmtPct(r.passRate)}</b>
                <span className="small muted">{r.medianDays === null ? t('dash.funnel.rate') : t('dash.funnel.rateDays', { d: fmtDays(r.medianDays, lang) })}</span>
              </div>
            </div>
          )
        })}
        <div className="funnel-row hired">
          <div className="funnel-name"><span className="small muted">{t('dash.funnel.end')}</span><b>{t('dash.funnel.hired')}</b></div>
          <div className="funnel-track"><div className="funnel-bar" style={{ width: `${(100 * f.hired) / base}%` }}><i className="pass" style={{ width: '100%' }} /></div></div>
          <div className="funnel-counts small" />
          <div className="funnel-rate"><b className="num">{f.hired}</b><span className="small muted">{t('dash.funnel.hiredSub')}</span></div>
        </div>
      </div>
      <div className="legend small muted" aria-hidden="true">
        <span><i className="pass" />{t('dash.funnel.lPass')}</span><span><i className="fail" />{t('dash.funnel.lFail')}</span><span><i className="wait" />{t('dash.funnel.lWait')}</span>
      </div>
    </Card>
  )
}

export function TopCandidates({ cases, pagePosition }) {
  const { t } = useT()
  const positions = useMemo(() => positionsOf(cases).filter((p) => p.key !== NO_POSITION), [cases])
  const fallback = useMemo(() => positionsOf(cases.filter(isInProgress)).find((p) => p.key !== NO_POSITION)?.key || positions[0]?.key || '', [cases, positions])
  const [picked, setPicked] = useState(null)
  const position = pagePosition || picked || fallback
  const [res, setRes] = useState(null)
  useEffect(() => {
    let live = true
    topCandidates({ cases, position, k: 5, fetcher: hr.get }).then((r) => { if (live) setRes(r) })
    return () => { live = false }
  }, [cases, position])
  return (
    <Card title={t('dash.top.title')} actions={!pagePosition && positions.length > 1 && (
      <select className="select sm-select" aria-label={t('dash.positionFilter')} value={position} onChange={(e) => setPicked(e.target.value)}>
        {positions.map((p) => <option key={p.key} value={p.key}>{p.label.trim()}</option>)}
      </select>
    )}>
      {!res ? <div className="skeleton" style={{ height: 120 }} />
        : res.items.length === 0 ? <p className="muted small">{t('dash.top.empty')}</p>
        : (
          <ol className="top-list">
            {res.items.map((it, i) => (
              <li key={it.case_id}>
                <span className="top-rank num">{i + 1}</span>
                <div className="grow">
                  <Link to={`/interviews/${it.case_id}`} className="name">{it.name}</Link>
                  <div className="small muted num">
                    {it.phase_scores.map((p) => `P${p.order} ${p.score}`).join(' · ')}
                    {it.stage_order && ` · ${t('dash.top.reached', { phase: t(`phase.${ROUND_TYPE[it.stage_order]}`) })}`}
                  </div>
                  {it.reasons.length > 0 && <ul className="top-reasons small">{it.reasons.map((r, j) => <li key={j}>{r}</li>)}</ul>}
                </div>
                <b className="top-score num">{it.score}</b>
              </li>
            ))}
          </ol>
        )}
      {res && <p className="small muted-2 mt-8">{res.source === 'ai' ? t(res.pending ? 'dash.top.byAiPending' : 'dash.top.byAi') : t('dash.top.byScores')}</p>}
      {position && <Link to={`/ranking?position=${encodeURIComponent(position)}`} className="small">{t('dash.top.all')}</Link>}
    </Card>
  )
}

export function Upcoming({ items }) {
  const { t, lang } = useT()
  return (
    <Card title={t('dash.upcoming.title')}>
      {items.length === 0 ? <p className="muted small">{t('dash.upcoming.empty')}</p> : (
        <ul className="up-list">
          {items.map((u) => (
            <li key={`${u.case_id}-${u.order}`}>
              <span className="up-time num small">{fmtTime(u.at, lang)}</span>
              <Link to={`/interviews/${u.case_id}?phase=${u.order}`} className="name grow ellipsis">{u.name}</Link>
              <span className="small muted">{t(`phase.${u.type}`)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

// The cohort these figures follow, said on the card: they differ from the KPI row (activity by date) on purpose.
function CohortNote({ period }) {
  const { t } = useT()
  return <p className="small muted cohort-note">{period === 'all' ? t('dash.cohortAll') : t('dash.cohort', { days: period })}</p>
}

export function PositionTable({ rows, onPick, period }) {
  const { t, lang } = useT()
  const cols = ['candidates', 'inProgress', 'hired', 'rejected', 'hireRate', 'avgScore']
  return (
    <Card title={t('dash.pos.title')}>
      <CohortNote period={period} />
      {rows.length === 0 ? <p className="muted small">{t('dash.pos.empty')}</p> : (
        <div className="table-wrap">
          <table className="table pos-table">
            <thead><tr><th>{t('dash.pos.position')}</th>{cols.map((c) => <th key={c} className="r">{t(`dash.pos.${c}`)}</th>)}</tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.key}>
                  <td><button type="button" className="link-btn" onClick={() => onPick(r.key)}>{r.key === NO_POSITION ? t('dash.noPosition') : r.label.trim()}</button></td>
                  <td className="r num">{r.candidates}</td><td className="r num">{r.inProgress}</td><td className="r num">{r.hired}</td>
                  <td className="r num">{r.rejected}</td><td className="r num">{fmtPct(r.offerRate)}</td><td className="r num">{fmtNum(r.avgScore, lang)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export function IntegrityCard({ totals, period }) {
  const { t } = useT()
  return (
    <Card title={t('dash.integrity.title')}>
      <CohortNote period={period} />
      <div className="int-row">
        <div><div className="stat-value num">{totals.confirmed}</div><div className="small muted">{t('dash.integrity.confirmed', { n: totals.confirmed })}</div></div>
        <div><div className={`stat-value num ${totals.unreviewed ? 'warn-text' : ''}`}>{totals.unreviewed}</div><div className="small muted">{t('dash.integrity.unreviewed')}</div></div>
      </div>
      {totals.unreviewed > 0 && <Link to="/interviews" className="small mt-8" style={{ display: 'inline-block' }}>{t('dash.integrity.review')}</Link>}
    </Card>
  )
}
