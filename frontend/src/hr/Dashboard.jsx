// HR overview (/dashboard): pipeline figures computed from the case list (src/hr/metrics.js). The period and the
// position filter live in the URL (?period=30&position=<key>) so a refresh or a shared link keeps them.
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { errText, hr } from '../lib/api.js'
import { useHrEvents } from '../lib/events.js'
import { LIST_EVENTS, debounced } from '../lib/liveReload.js'
import { Button, Empty, Icon, LoadError, Segmented, useToast } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { byPosition, funnel, integrityTotals, kpis, needsYou, NO_POSITION, positionsOf, upcoming } from './metrics.js'
import { Funnel, IntegrityCard, KpiRow, NeedsYou, PositionTable, TopCandidates, Upcoming } from './dashboard/Panels.jsx'

export const PERIODS = ['7', '30', '90', 'all']

export function useCases() {
  const toast = useToast()
  const { t } = useT()
  const [cases, setCases] = useState(null)
  const [error, setError] = useState(null)
  const loaded = useRef(false) // on screen already: a failed refresh only toasts
  const load = () => hr.get('/cases?q=').then((c) => { loaded.current = true; setCases(c); setError(null) }).catch((e) => {
    if (loaded.current) toast(errText(e, t), true)
    else setError(errText(e, t))
  })
  useEffect(() => { load() }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const reload = useRef(null)
  reload.current = load
  const onEvent = useMemo(() => debounced(() => reload.current(), 1000), [])
  useEffect(() => onEvent.cancel, [onEvent])
  useHrEvents((e) => { if (LIST_EVENTS.has(e.type)) onEvent() })
  return { cases, error, retry: () => { setError(null); load() } }
}

export default function Dashboard() {
  const { t } = useT()
  const [params, setParams] = useSearchParams()
  const period = PERIODS.includes(params.get('period')) ? params.get('period') : '30'
  const position = params.get('position') || ''
  const set = (k, v, dflt) => setParams((p) => { const n = new URLSearchParams(p); if (v === dflt) n.delete(k); else n.set(k, v); return n }, { replace: true })
  const { cases, error, retry } = useCases()
  const nav = useNavigate()
  const positions = useMemo(() => positionsOf(cases || []), [cases])
  const figs = useMemo(() => {
    if (!cases) return null
    const now = new Date()
    const f = { period, position, now }
    return {
      needs: needsYou(cases), k: kpis(cases, f), funnel: funnel(cases, f), up: upcoming(cases, now),
      pos: byPosition(cases, { period, now }).filter((r) => !position || r.key === position), integrity: integrityTotals(cases, f),
    }
  }, [cases, period, position])

  return (
    <div className="page dash">
      <div className="page-head">
        <div className="grow"><h1>{t('dash.title')}</h1></div>
        <Segmented value={period} onChange={(v) => set('period', v, '30')} options={PERIODS.map((p) => [p, t(`dash.period.${p}`)])} />
        <select className="select dash-pos" aria-label={t('dash.positionFilter')} value={position} onChange={(e) => set('position', e.target.value, '')}>
          <option value="">{t('dash.allPositions')}</option>
          {positions.map((p) => <option key={p.key} value={p.key}>{p.key === NO_POSITION ? t('dash.noPosition') : p.label.trim()}</option>)}
        </select>
      </div>
      {!cases && error ? <LoadError message={error} onRetry={retry} />
        : !cases ? <div className="dash-grid">{[1, 2, 3, 4].map((i) => <div key={i} className="skeleton" style={{ height: 120 }} />)}</div>
        : cases.length === 0 ? (
          <Empty action={<Button variant="primary" size="sm" onClick={() => nav('/interviews/new')}><Icon name="plus" size={14} />{t('hr.ux.addFirst')}</Button>}>{t('hr.ux.emptyNone')}</Empty>
        ) : (
          <div className="col gap-16">
            <NeedsYou counts={figs.needs} />
            <KpiRow k={figs.k} period={period} />
            <Funnel f={figs.funnel} period={period} />
            <div className="grid-2">
              <TopCandidates cases={cases} pagePosition={position} />
              <Upcoming items={figs.up} />
            </div>
            <div className="dash-split">
              <PositionTable rows={figs.pos} period={period} onPick={(k) => set('position', k, '')} />
              <IntegrityCard totals={figs.integrity} period={period} />
            </div>
          </div>
        )}
    </div>
  )
}
