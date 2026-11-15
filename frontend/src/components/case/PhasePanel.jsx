import { useState } from 'react'
import InterviewersBox from '@/components/case/InterviewersBox.jsx'
import OaEditor from '@/components/case/OaEditor.jsx'
import PhaseLinks from '@/components/case/PhaseLinks.jsx'
import ResultsCard from '@/components/case/ResultsCard.jsx'
import ScheduleBox from '@/components/case/ScheduleBox.jsx'
import ScreeningEditor from '@/components/case/ScreeningEditor.jsx'
import {
  approveSession, cancelSession, createQuestionSet, rescheduleSession, saveStructure,
} from '@/api/caseSetup.js'
import {
  bankRef, buildOaStructure, buildScreeningStructure, cleanQuestions, hasOaItems, hasResults,
  initialScreening, isDraft, needsInterviewers, panelKind, parseOaStructure, phaseStatus,
  phaseTitle, questionSetBody, sameQuestions,
} from '@/utils/caseSetup.js'

const CONTENT_TITLE = { oa: 'Test content', screening: 'Screening content', interview: 'Content' }

// One phase of the case (SOW-13 §3): its content (OA bank picks, screening
// questions, nothing for the interview), interviewers, schedule, links and,
// once it ran, the results with HR's evaluation. `previous` = the phase
// before it: the next phase is gated on its pass (P1).
export default function PhasePanel({ caseInfo, phase, previous, focusToken, onChanged, onScheduleNext }) {
  const session = phase.session
  const kind = panelKind(phase)
  const draft = isDraft(session)
  const status = phaseStatus(session)
  const [oa, setOa] = useState(() => parseOaStructure(session.structure))
  const [screening, setScreening] = useState(() => initialScreening(session.structure))
  const [interviewers, setInterviewers] = useState(() => phase.interviewers ?? [])
  const withPeople = needsInterviewers(phase)
  const gated = phase.phase > 1 && previous?.hr?.decision !== 'pass'
  const refreshKey = `${session.status}|${session.scheduled_at ?? ''}`

  // The phase content as a session structure; null when there is nothing to
  // save (the phase-3 interview is set up during the call).
  async function contentStructure() {
    if (kind === 'oa') {
      if (!hasOaItems(oa)) throw new Error('Pick at least one quiz item or coding problem.')
      return buildOaStructure(oa, session.structure)
    }
    if (kind !== 'screening') return null
    if (screening.loading) throw new Error('The questions are still loading.')
    const questions = cleanQuestions(screening.questions)
    if (!questions.length) throw new Error('Add at least one question.')
    const { baseline } = screening
    let ref = baseline && sameQuestions(questions, baseline.items) ? baseline.ref : null
    if (!ref) { // new or edited questions: a question set of their own
      const created = await createQuestionSet(questionSetBody(questions, {
        candidateName: caseInfo.candidate_name,
        position: caseInfo.position,
        language: caseInfo.language,
      }))
      ref = bankRef(created)
      setScreening((s) => ({ ...s, baseline: { ref, items: questions } }))
    }
    return buildScreeningStructure(
      { questionSetRef: ref, followups: screening.followups, mode: session.mode },
      session.structure,
    )
  }

  async function saveContent() {
    const structure = await contentStructure()
    if (structure) await saveStructure(session.id, structure)
  }

  async function save() {
    await saveContent()
    onChanged()
  }

  // "Done & Send invite": save the content, then approve (links + mails).
  async function send(scheduledAt) {
    if (gated && !window.confirm(
      `Phase ${phase.phase - 1} has not been passed yet. Send the Phase ${phase.phase} invite anyway?`,
    )) return false
    if (withPeople && !interviewers.length && !window.confirm(
      'No interviewer has been added. Send the candidate invite anyway?',
    )) return false
    await saveContent()
    await approveSession(session.id, scheduledAt)
    onChanged()
  }

  async function reschedule(scheduledAt) {
    await rescheduleSession(session.id, scheduledAt)
    onChanged()
  }

  async function cancel() {
    if (!window.confirm(`Cancel Phase ${phase.phase}? Its links stop working until you set a new time.`)) {
      return false
    }
    await cancelSession(session.id)
    onChanged()
  }

  return (
    <section className="card cs-panel" aria-labelledby={`phase-${phase.phase}-title`}>
      <header className="cs-panel__head">
        <h2 id={`phase-${phase.phase}-title`}>Phase {phase.phase} · {phaseTitle(phase.phase)}</h2>
        <span className={`badge badge--${status.tone}`}>{status.label}</span>
      </header>

      {draft && gated && (
        <div className="cs-note cs-note--warn">
          Phase {phase.phase - 1} has not been passed yet. Phases are gated by HR: evaluate the
          previous phase, pass it, then send this invite. You can prepare the content meanwhile.
        </div>
      )}

      {hasResults(session) && (
        <ResultsCard caseId={caseInfo.id} phase={phase} onSaved={onChanged} onScheduleNext={onScheduleNext} />
      )}

      <div className="cs-block">
        <div className="cs-block__head">
          <h3>{CONTENT_TITLE[kind]}</h3>
          {!draft && kind !== 'interview' && <span className="hint">Invite sent — the content is locked.</span>}
        </div>
        {kind === 'oa' && <OaEditor value={oa} onChange={setOa} locked={!draft} />}
        {kind === 'screening' && (
          <ScreeningEditor
            caseId={caseInfo.id}
            sessionId={session.id}
            mode={session.mode}
            value={screening}
            setValue={setScreening}
            locked={!draft}
            onModeChanged={onChanged}
          />
        )}
        {kind === 'interview' && (
          <div className="cs-note">
            No setup needed — the interviewer picks coding tasks or questions during the call.
          </div>
        )}
      </div>

      {withPeople && (
        <InterviewersBox
          sessionId={session.id}
          list={interviewers}
          onChange={setInterviewers}
          refreshKey={refreshKey}
          scheduled={!draft}
          readOnly={hasResults(session)}
        />
      )}

      <ScheduleBox
        session={session}
        focusToken={focusToken}
        onSave={kind === 'interview' ? null : save}
        onSend={send}
        onReschedule={reschedule}
        onCancel={cancel}
      />

      {!draft && <PhaseLinks sessionId={session.id} fallback={phase.links} refreshKey={refreshKey} />}
    </section>
  )
}
