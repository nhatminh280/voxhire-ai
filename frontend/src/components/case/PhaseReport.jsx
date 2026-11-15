import { useEffect, useState } from 'react'
import IntegrityChips from '@/components/case/IntegrityChips.jsx'
import IntegrityTimeline from '@/components/case/IntegrityTimeline.jsx'
import { getIntegrity, getRecordings, getSessionReport } from '@/api/caseSetup.js'
import {
  errorText, formatClock, formatDuration, formatWhen, hrDecision, modeLabel, oaBreakdown,
  phaseStatus, phaseTitle, scoreLabel, verdict,
} from '@/utils/caseSetup.js'

const SPEAKERS = { candidate: 'Candidate', interviewer: 'Interviewer' }

// One phase in the final report (SOW-13 B10), anchored at #phase-N: the AI's
// score, verdict, summary, strengths and concerns, HR's evaluation, the
// integrity timeline with jumps into the video, and the recordings.
export default function PhaseReport({ phase, onPlay }) {
  const session = phase.session
  const sid = session?.id
  const ran = Boolean(session) && !['draft', 'created', 'scheduled'].includes(session.status)
  const hasReport = Boolean(phase.report)
  const [integrity, setIntegrity] = useState(null)
  const [integrityError, setIntegrityError] = useState(null)
  const [recordings, setRecordings] = useState(null)
  const [full, setFull] = useState(null)

  useEffect(() => {
    if (!sid || !ran) return undefined
    let alive = true
    getIntegrity(sid)
      .then((data) => { if (alive) setIntegrity(data) })
      .catch((e) => { if (alive) setIntegrityError(errorText(e, 'The integrity timeline')) })
    getRecordings(sid)
      .then((rows) => { if (alive) setRecordings(rows ?? []) })
      .catch(() => { /* the overview's list stays */ })
    return () => { alive = false }
  }, [sid, ran])

  // Strengths and concerns live in the full report only.
  useEffect(() => {
    if (!sid || !hasReport) return undefined
    let alive = true
    getSessionReport(sid)
      .then((res) => { if (alive) setFull(res?.report ?? null) })
      .catch(() => { /* the overview's summary stays */ })
    return () => { alive = false }
  }, [sid, hasReport])

  const status = phaseStatus(session)
  const mode = session?.type === 'screening' ? modeLabel(session.mode) : null
  const report = { ...(phase.report ?? {}), ...(full ?? {}) }
  const aiVerdict = verdict(report.verdict_hint)
  const decision = hrDecision(phase.hr?.decision)
  const parts = recordings ?? phase.recordings ?? []
  const oaLines = oaBreakdown(report.oa)

  return (
    <section id={`phase-${phase.phase}`} className="card fr-section">
      <header className="cs-panel__head">
        <h2>Phase {phase.phase} · {phaseTitle(phase.phase)}{mode ? ` · ${mode}` : ''}</h2>
        <span className={`badge badge--${status.tone}`}>
          {status.label}{status.at ? ` · ${formatWhen(status.at)}` : ''}
        </span>
      </header>

      {!ran ? (
        <div className="report-muted">This phase has not run yet.</div>
      ) : (
        <>
          <div className="fr-cols">
            <div className="fr-col">
              <h3>AI evaluation</h3>
              {hasReport || full ? (
                <>
                  <div className="cs-score">
                    <span className="cs-score__value">{scoreLabel(report) ?? '—'}</span>
                    {aiVerdict && <span className={`badge badge--${aiVerdict.tone}`}>AI verdict: {aiVerdict.label}</span>}
                  </div>
                  {oaLines.length > 0 && <div className="report-muted">{oaLines.join(' · ')}</div>}
                  {report.summary && <p className="cs-summary">{report.summary}</p>}
                  <Bullets title="Strengths" items={report.strengths} />
                  <Bullets title="Concerns" items={report.concerns} />
                </>
              ) : (
                <div className="report-muted">
                  {session.status === 'evaluating' ? 'The AI report is being generated…' : 'No AI report.'}
                </div>
              )}
            </div>
            <div className="fr-col">
              <h3>HR evaluation</h3>
              {decision && (
                <span className={`badge badge--${decision.tone}`}>
                  {decision.done}{phase.hr?.evaluated_at ? ` · ${formatWhen(phase.hr.evaluated_at)}` : ''}
                </span>
              )}
              {phase.hr?.evaluation
                ? <p className="cs-summary fr-pre">{phase.hr.evaluation}</p>
                : <div className="report-muted">No evaluation written.</div>}
            </div>
          </div>

          <div className="cs-block">
            <h3>Integrity</h3>
            <IntegrityChips integrity={integrity ?? phase.integrity} />
            {report.integrity_note && <p className="cs-summary">{report.integrity_note}</p>}
            {integrityError && <div className="report-muted">{integrityError}</div>}
            {integrity && <IntegrityTimeline events={integrity.events} recordings={parts} onPlay={onPlay} />}
          </div>

          <div className="cs-block">
            <h3>Recordings</h3>
            {parts.length === 0 ? (
              <div className="report-muted">No recording.</div>
            ) : (
              <ul className="fr-recs">
                {parts.map((r) => (
                  <li key={r.id} className="fr-rec">
                    <span>
                      <b>{r.kind === 'audio' ? 'Audio' : 'Video'}</b>
                      {' · '}{SPEAKERS[r.speaker] ?? r.speaker ?? 'Candidate'}
                      {r.display_name ? ` (${r.display_name})` : ''}
                    </span>
                    <span className="report-muted">
                      {r.started_at ? formatClock(r.started_at) : ''} · {formatDuration(r.duration_s)}
                      {r.status && r.status !== 'ready' ? ` · ${r.status}` : ''}
                    </span>
                    <button
                      type="button"
                      className="btn btn--ghost btn--xs"
                      disabled={!r.url}
                      onClick={() => onPlay({
                        src: r.url,
                        seekS: 0,
                        kind: r.kind,
                        title: `${r.kind === 'audio' ? 'Audio' : 'Video'} · ${SPEAKERS[r.speaker] ?? 'Candidate'}`,
                        caption: r.display_name || null,
                      })}
                    >
                      ▶ Play
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </section>
  )
}

function Bullets({ title, items }) {
  if (!items?.length) return null
  return (
    <div>
      <div className="cs-label">{title}</div>
      <ul className="fr-list">
        {items.map((item, i) => <li key={i}>{typeof item === 'string' ? item : JSON.stringify(item)}</li>)}
      </ul>
    </div>
  )
}
