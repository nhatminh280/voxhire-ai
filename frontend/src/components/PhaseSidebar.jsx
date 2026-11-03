import { useState } from 'react'
import { Icon } from '@/components/icons.jsx'
import { KIND_META } from '@/constants/phases.js'

// Candidate-facing live phase sidebar (P11): the plan's question set, static,
// with the question engine's progress painted on top of it from
// ui:phase_changed events. With the engine flag off (or a v1 plan) it renders
// statically — no highlight, by design.

function KindBadge({ kind }) {
  const meta = KIND_META[kind] || { label: kind, color: '#9ca3af' }
  return (
    <span
      className="ps-kind"
      style={{ color: meta.color, borderColor: meta.color }}
    >
      {meta.label}
    </span>
  )
}

const STATE_MARK = {
  asked: { icon: 'clock', label: 'In progress', cls: 'ps-q--current' },
  answered: { icon: 'check', label: 'Answered', cls: 'ps-q--done' },
  skipped: { icon: 'mute', label: 'Skipped', cls: 'ps-q--skipped' },
}

function metaText(answered, skipped) {
  const parts = [`${answered} answered`]
  if (skipped) parts.push(`${skipped} skipped`)
  return parts.join(' · ')
}

function QuestionRow({ question, index, state }) {
  const mark = STATE_MARK[state] ?? null
  return (
    <div className={`ps-q ${mark?.cls || ''}`}>
      <span className="ps-q__num">{index}</span>
      <span className="ps-q__text">{question.text}</span>
      {mark && (
        <span className={`ps-q__mark ps-q__mark--${state}`} title={mark.label}>
          <Icon name={mark.icon} size={11} />
        </span>
      )}
    </div>
  )
}

export default function PhaseSidebar({ phases, progress, mode = 'interview' }) {
  const [open, setOpen] = useState(true)
  const list = Array.isArray(phases) ? phases : []
  if (!list.length) return null
  const questionStates = progress?.questionStates || {}

  // mode=code highlights the coding phase regardless of the engine's current
  // phase (the engine skips non-paced phases when it resumes after code mode);
  // mode=interview highlights whatever phase the engine last reported.
  const activePhaseId =
    mode === 'code'
      ? (list.find((p) => p.kind === 'coding') || {}).id ?? null
      : progress?.currentPhaseId ?? null

  const answered = Object.values(questionStates).filter((s) => s === 'answered').length
  const skipped = Object.values(questionStates).filter((s) => s === 'skipped').length

  return (
    <div className="ps">
      <button type="button" className="ps__head" onClick={() => setOpen((o) => !o)}>
        <Icon name="doc" size={13} />
        <span>Interview plan</span>
        <span className="ps__meta">
          {answered + skipped > 0 ? metaText(answered, skipped) : `${list.length} phases`}
        </span>
        <Icon name={open ? 'chevron' : 'arrow'} size={12} />
      </button>
      {open && (
        <div className="ps__body">
          {list.map((phase) => {
            const questions = phase.questions || []
            const active = phase.id === activePhaseId
            return (
              <div key={phase.id} className={`ps-phase ${active ? 'ps-phase--active' : ''}`}>
                <div className="ps-phase__head">
                  <KindBadge kind={phase.kind} />
                  <span className="ps-phase__title">{phase.title}</span>
                </div>
                {questions.length ? (
                  <div className="ps-phase__qs">
                    {questions.map((q, i) => (
                      <QuestionRow
                        key={q.id || i}
                        question={q}
                        index={i + 1}
                        state={questionStates[q.id]}
                      />
                    ))}
                  </div>
                ) : (
                  <div className="ps-phase__note">Conversational</div>
                )}
              </div>
            )
          })}
          {progress?.finished && (
            <div className="ps-phase__note">All scripted questions covered.</div>
          )}
        </div>
      )}
    </div>
  )
}
