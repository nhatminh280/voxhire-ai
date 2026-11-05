import CodePanel from '@/components/CodePanel.jsx'
import CognitivePanel from '@/components/CognitivePanel.jsx'
import MultiProblemFrame from '@/components/MultiProblemFrame.jsx'
import SandpackPanel from '@/components/SandpackPanel.jsx'
import { problemLabels } from '@/constants/problems.js'

// Normalize whatever assignment shape we have into { type, coding, cognitive }.
// Accepts the structured Assignment object, or a legacy coding_assignment that
// only carries the coding fields (back-compat with interview.plan).
function normalize(assignment, fallbackProblem) {
  if (assignment?.type === 'cognitive') {
    return { type: 'cognitive', cognitive: assignment.cognitive }
  }
  if (assignment?.type === 'coding') {
    return { type: 'coding', coding: assignment.coding }
  }
  if (fallbackProblem) {
    return { type: 'coding', coding: fallbackProblem }
  }
  return null
}

export default function AssignmentPanel({
  interviewId,
  assignment,
  fallbackProblem,
  assistantEnabled = true,
  savedCode = null,
  savedFiles = null,
  savedAnswers = null,
  finished = false,
  onDone,
  // Multi-problem coding part (issue #7): the open problem's state from
  // ui:problem (null = single-problem session, rendered exactly as before),
  // the session language for the labels, and the per-problem submit hook.
  multi = null,
  language = 'en',
  onProblemSubmitted,
}) {
  if (multi) {
    return (
      <MultiProblem
        interviewId={interviewId}
        assignment={assignment}
        multi={multi}
        language={language}
        assistantEnabled={assistantEnabled}
        savedCode={savedCode}
        savedFiles={savedFiles}
        onProblemSubmitted={onProblemSubmitted}
      />
    )
  }

  const norm = normalize(assignment, fallbackProblem)

  if (!norm) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <span style={{ color: 'var(--color-muted)', fontSize: 13 }}>
          No assignment available yet.
        </span>
      </div>
    )
  }

  if (norm.type === 'cognitive') {
    return (
      <CognitivePanel
        interviewId={interviewId}
        test={norm.cognitive}
        savedAnswers={savedAnswers}
        finished={finished}
        onDone={onDone}
      />
    )
  }

  if (norm.coding?.mode === 'project') {
    return (
      <SandpackPanel
        interviewId={interviewId}
        problem={norm.coding}
        aiEnabled={norm.coding?.ai_assistant_enabled}
        assistantEnabled={assistantEnabled}
        savedFiles={savedFiles}
        finished={finished}
        onDone={onDone}
      />
    )
  }

  return (
    <CodePanel
      interviewId={interviewId}
      problem={norm.coding}
      mode={norm.coding?.mode}
      aiEnabled={norm.coding?.ai_assistant_enabled}
      assistantEnabled={assistantEnabled}
      savedCode={savedCode}
      finished={finished}
      onDone={onDone}
    />
  )
}

// One problem of a multi-problem set: worked on in order, never revisited.
// Keyed by index so the next problem mounts a fresh editor from ITS starter
// code; submitting locks only this problem (B3c) and keeps the code screen —
// the agent asks about the solution before ui:problem opens the next one.
function MultiProblem({
  interviewId,
  assignment,
  multi,
  language,
  assistantEnabled,
  savedCode,
  savedFiles,
  onProblemSubmitted,
}) {
  const t = problemLabels(language)
  const problem = multi.problem ?? assignment?.problems?.[multi.index] ?? null
  const locked = multi.submitted.includes(multi.index)
  const done = () => onProblemSubmitted?.(multi.index)

  if (!problem) {
    return (
      <MultiProblemFrame state={multi} language={language}>
        <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <span style={{ color: 'var(--color-muted)', fontSize: 13 }}>Loading the problem…</span>
        </div>
      </MultiProblemFrame>
    )
  }

  return (
    <MultiProblemFrame state={multi} language={language}>
      {problem.mode === 'project' ? (
        <SandpackPanel
          key={`problem-${multi.index}`}
          interviewId={interviewId}
          problem={problem}
          aiEnabled={problem.ai_assistant_enabled}
          assistantEnabled={assistantEnabled}
          savedFiles={savedFiles}
          finished={locked}
          onDone={done}
          problemIndex={multi.index}
          submitLabel={t.submit}
          confirmSubmit={t.confirm}
        />
      ) : (
        <CodePanel
          key={`problem-${multi.index}`}
          interviewId={interviewId}
          problem={problem}
          mode={problem.mode}
          aiEnabled={problem.ai_assistant_enabled}
          assistantEnabled={assistantEnabled}
          savedCode={savedCode}
          finished={locked}
          onDone={done}
          problemIndex={multi.index}
          submitLabel={t.submit}
          confirmSubmit={t.confirm}
        />
      )}
    </MultiProblemFrame>
  )
}
