import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Icon, Spinner } from '@/components/icons.jsx'
import PhaseStepper from '@/components/PhaseStepper.jsx'
import CandidateCard from '@/components/case/CandidateCard.jsx'
import PhasePanel from '@/components/case/PhasePanel.jsx'
import { ensurePhases, getOverview } from '@/api/caseSetup.js'
import {
  defaultPhase, errorText, finalDecision, isUnavailable, phaseTitle,
} from '@/utils/caseSetup.js'

// While a phase runs or its AI report is being written, the screen reloads
// the overview this often (only while the tab is visible).
const POLL_MS = 10000
const LIVE = new Set(['in_progress', 'evaluating'])

// /interviews/:id — the one setup screen per candidate (SOW-13 B11): the
// candidate, Phase 1 OA → Phase 2 Screening → Phase 3 Interview, the
// selected phase's content, interviewers, schedule, links and results.
export default function CaseSetup() {
  const { id } = useParams()
  return <CaseSetupPage key={id} caseId={id} />
}

function CaseSetupPage({ caseId }) {
  const [overview, setOverview] = useState(null)
  const [failure, setFailure] = useState(null) // {text, unavailable, status}
  const [warning, setWarning] = useState(null)
  const [selected, setSelected] = useState(null)
  const [focus, setFocus] = useState(null) // {phase, nonce}: focus its schedule field
  const [round, setRound] = useState(0)
  const phasesReady = useRef(false)
  const reload = useCallback(() => setRound((n) => n + 1), [])

  // The three phases are created once (idempotent), then the overview loads.
  useEffect(() => {
    let alive = true
    const prepare = phasesReady.current
      ? Promise.resolve()
      : ensurePhases(caseId).then(
        () => { phasesReady.current = true },
        (e) => {
          phasesReady.current = true
          if (alive && !isUnavailable(e)) setWarning(errorText(e, 'Preparing the three phases'))
        },
      )
    prepare
      .then(() => getOverview(caseId))
      .then((data) => {
        if (!alive) return
        setOverview(data)
        setFailure(null)
        setSelected((current) => current ?? defaultPhase(data?.phases))
      })
      .catch((e) => {
        if (alive) setFailure({ text: errorText(e, 'The case overview'), unavailable: isUnavailable(e), status: e.status })
      })
    return () => { alive = false }
  }, [caseId, round])

  const live = (overview?.phases ?? []).some((p) => LIVE.has(p.session?.status))
  useEffect(() => {
    if (!live) return undefined
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') reload()
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [live, reload])

  const select = useCallback((n) => {
    setSelected(n)
    setFocus(null)
  }, [])

  // A phase is missing (the POST failed earlier): create the phases again.
  const retryPhases = useCallback(() => {
    phasesReady.current = false
    setWarning(null)
    reload()
  }, [reload])

  const scheduleNext = useCallback((n) => {
    setSelected(n)
    setFocus({ phase: n, nonce: Date.now() })
  }, [])

  if (!overview) {
    return (
      <Shell>
        {failure ? <LoadFailure failure={failure} onRetry={reload} /> : <div className="cs-loading"><Spinner size={28} /></div>}
      </Shell>
    )
  }

  const info = overview.case ?? {}
  const phases = [...(overview.phases ?? [])].sort((a, b) => a.phase - b.phase)
  const decision = finalDecision(info.final_decision)

  return (
    <Shell>
      <header className="cs-head">
        <Link to="/interviews" className="cs-back">
          <Icon name="arrow" size={12} style={{ transform: 'rotate(180deg)' }} /> All interviews
        </Link>
        <div className="cs-head__row">
          <div>
            <h1>{info.candidate_name || 'Candidate'}</h1>
            <div className="report-muted">{info.position || '—'}</div>
          </div>
          <div className="cs-head__actions">
            <span className={`badge badge--${decision ? decision.tone : 'idle'}`}>
              {decision ? `Final decision: ${decision.done}` : 'No final decision'}
            </span>
            <button type="button" className="btn btn--ghost btn--sm" onClick={reload} title="Reload the case">
              <Icon name="refresh" size={14} /> Refresh
            </button>
            <Link className="btn btn--primary btn--sm" to={`/interviews/${caseId}/report`}>
              <Icon name="doc" size={14} /> Final report
            </Link>
          </div>
        </div>
      </header>

      {warning && <div className="cs-note cs-note--warn cs-gap">{warning}</div>}
      {failure && <div className="cs-note cs-note--warn cs-gap">{failure.text}</div>}

      <div className="cs-layout">
        <CandidateCard caseInfo={info} onSaved={reload} />
        <div className="cs-main">
          <PhaseStepper phases={phases} selected={selected} onSelect={select} />
          {[1, 2, 3].map((n) => {
            const phase = phases.find((p) => p.phase === n)
            if (!phase?.session) {
              return n === selected ? <MissingPhase key={n} n={n} onRetry={retryPhases} /> : null
            }
            // Every panel stays mounted (hidden when not selected) so a draft
            // survives switching between phases.
            return (
              <div key={phase.session.id} hidden={n !== selected}>
                <PhasePanel
                  caseInfo={info}
                  phase={phase}
                  previous={phases.find((p) => p.phase === n - 1)}
                  focusToken={focus?.phase === n ? focus.nonce : 0}
                  onChanged={reload}
                  onScheduleNext={scheduleNext}
                />
              </div>
            )
          })}
        </div>
      </div>
    </Shell>
  )
}

function Shell({ children }) {
  return <main className="page"><div className="container">{children}</div></main>
}

function LoadFailure({ failure, onRetry }) {
  let text = failure.text
  if (failure.unavailable) {
    text = 'The case setup is not available yet: this backend does not serve the three-phase case overview.'
  } else if (failure.status === 401) {
    text = 'Your session has expired. Sign in again to open this case.'
  }
  return (
    <div className="card cs-card cs-failure">
      <p>{text}</p>
      <div className="cs-actions">
        {failure.status === 401
          ? <Link className="btn btn--primary btn--sm" to="/">Sign in</Link>
          : <button type="button" className="btn btn--primary btn--sm" onClick={onRetry}>Try again</button>}
        <Link className="btn btn--ghost btn--sm" to="/interviews">All interviews</Link>
      </div>
    </div>
  )
}

function MissingPhase({ n, onRetry }) {
  return (
    <div className="card cs-panel">
      <p>Phase {n} · {phaseTitle(n)} has not been created yet.</p>
      <div className="cs-actions">
        <button type="button" className="btn btn--ghost btn--sm" onClick={onRetry}>Reload</button>
      </div>
    </div>
  )
}
