// HR's "Candidate's questions": what the candidate asked in the closing part of a Phase 2 AI-led session. The AI told
// them HR would reply by email, so the section is shown only there, and only when there is something to answer.

/** The questions to list for a phase of the final report, or [] when the section must not show. */
export function candidateQuestionsOf(phase) {
  if (!phase || phase.type !== 'screening' || phase.mode !== 'ai_led') return []
  return (phase.candidate_questions || []).filter((q) => q && typeof q.text === 'string' && q.text.trim())
}
