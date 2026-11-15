import { useCallback, useEffect, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { Icon, Spinner } from '@/components/icons.jsx'
import VideoModal from '@/components/VideoModal.jsx'
import DecisionForm from '@/components/case/DecisionForm.jsx'
import PhaseReport from '@/components/case/PhaseReport.jsx'
import RollupCard from '@/components/case/RollupCard.jsx'
import { getOverview } from '@/api/caseSetup.js'
import { errorText, isUnavailable, rollupFrom } from '@/utils/caseSetup.js'

// /interviews/:id/report — the final report over the three phases (SOW-13
// B10): the AI roll-up, each phase (#phase-N) with its scores, HR notes and
// integrity timeline (▶ jumps into the video at the moment − 5 s), and HR's
// final decision.
export default function FinalReport() {
  const { id } = useParams()
  return <FinalReportPage key={id} caseId={id} />
}

function FinalReportPage({ caseId }) {
  const location = useLocation()
  const [overview, setOverview] = useState(null)
  const [failure, setFailure] = useState(null)
  const [round, setRound] = useState(0)
  const [video, setVideo] = useState(null) // {src, seekS, kind, title, caption}
  const reload = useCallback(() => setRound((n) => n + 1), [])
  const closeVideo = useCallback(() => setVideo(null), [])

  useEffect(() => {
    let alive = true
    getOverview(caseId)
      .then((data) => {
        if (!alive) return
        setOverview(data)
        setFailure(null)
      })
      .catch((e) => {
        if (alive) setFailure({ text: errorText(e, 'The final report'), unavailable: isUnavailable(e), status: e.status })
      })
    return () => { alive = false }
  }, [caseId, round])

  // "Open in final report" links here with #phase-N: scroll there once loaded.
  const loaded = Boolean(overview)
  useEffect(() => {
    if (!loaded || !location.hash) return
    document.getElementById(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView({ block: 'start' })
  }, [loaded, location.hash])

  const patchCase = useCallback((patch) => {
    setOverview((o) => (o ? { ...o, case: { ...o.case, ...patch } } : o))
  }, [])

  function onRollup(response) {
    const rollup = rollupFrom(response)
    if (rollup) patchCase({ rollup_report: rollup })
    else reload()
  }

  if (!overview) {
    return (
      <Shell>
        {failure ? (
          <div className="card cs-card cs-failure">
            <p>
              {failure.unavailable
                ? 'The final report is not available yet: this backend does not serve the three-phase case overview.'
                : failure.status === 401 ? 'Your session has expired. Sign in again to open this report.' : failure.text}
            </p>
            <div className="cs-actions">
              <button type="button" className="btn btn--primary btn--sm" onClick={reload}>Try again</button>
              <Link className="btn btn--ghost btn--sm" to={`/interviews/${caseId}`}>Back to the case</Link>
            </div>
          </div>
        ) : <div className="cs-loading"><Spinner size={28} /></div>}
      </Shell>
    )
  }

  const info = overview.case ?? {}
  const phases = [...(overview.phases ?? [])].sort((a, b) => a.phase - b.phase)
  return (
    <Shell>
      <header className="cs-head">
        <Link to={`/interviews/${caseId}`} className="cs-back">
          <Icon name="arrow" size={12} style={{ transform: 'rotate(180deg)' }} /> Back to the case
        </Link>
        <div className="cs-head__row">
          <div>
            <h1>Final report · {info.candidate_name || 'Candidate'}</h1>
            <div className="report-muted">
              {[info.position, info.candidate_email, info.candidate_phone].filter(Boolean).join(' · ') || '—'}
            </div>
          </div>
          <nav className="cs-head__actions" aria-label="Report sections">
            {phases.map((p) => (
              <a key={p.phase} className="btn btn--ghost btn--xs" href={`#phase-${p.phase}`}>Phase {p.phase}</a>
            ))}
            <a className="btn btn--ghost btn--xs" href="#decision">Decision</a>
          </nav>
        </div>
      </header>

      <div className="fr-stack">
        <RollupCard caseId={caseId} rollup={info.rollup_report} onGenerated={onRollup} />
        {phases.map((p) => <PhaseReport key={p.session?.id ?? p.phase} phase={p} onPlay={setVideo} />)}
        <DecisionForm caseId={caseId} caseInfo={info} onSaved={patchCase} />
      </div>

      {video && <VideoModal {...video} onClose={closeVideo} />}
    </Shell>
  )
}

function Shell({ children }) {
  return <main className="page"><div className="container">{children}</div></main>
}
