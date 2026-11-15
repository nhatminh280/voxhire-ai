import { Icon } from '@/components/icons.jsx'
import { PHASES, formatWhen, hrDecision, modeLabel, phaseStatus } from '@/utils/caseSetup.js'

// Phase 1 OA → Phase 2 Screening → Phase 3 Interview (SOW-13 B11). Each
// step shows its status and HR's decision; clicking a step selects its panel.
// `phases` = the overview's phases (a missing one reads "Not set up").
export default function PhaseStepper({ phases, selected, onSelect }) {
  return (
    <ol className="pstep" aria-label="Interview phases">
      {PHASES.map((def, i) => {
        const phase = phases.find((p) => p.phase === def.phase)
        const status = phaseStatus(phase?.session)
        const decision = hrDecision(phase?.hr?.decision)
        const mode = def.type === 'screening' ? modeLabel(phase?.session?.mode) : null
        const active = selected === def.phase
        const passed = decision?.id === 'pass'
        return (
          <li key={def.phase} className="pstep__item">
            <button
              type="button"
              className={`pstep__btn${active ? ' is-active' : ''}${passed ? ' is-done' : ''}`}
              aria-current={active ? 'step' : undefined}
              onClick={() => onSelect(def.phase)}
            >
              <span className="pstep__num">
                {passed ? <Icon name="check" size={14} /> : def.phase}
              </span>
              <span className="pstep__body">
                <span className="pstep__title">Phase {def.phase} · {def.title}</span>
                {mode && <span className="pstep__mode">{mode}</span>}
                <span className={`pstep__status pstep__status--${status.tone}`}>
                  {status.label}{status.at ? ` · ${formatWhen(status.at)}` : ''}
                </span>
                {decision && (
                  <span className={`badge badge--${decision.tone} pstep__decision`}>{decision.done}</span>
                )}
              </span>
            </button>
            {i < PHASES.length - 1 && (
              <span className="pstep__arrow" aria-hidden="true"><Icon name="arrow" size={14} /></span>
            )}
          </li>
        )
      })}
    </ol>
  )
}
