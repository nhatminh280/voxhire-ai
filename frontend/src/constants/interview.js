// New-interview page: the empty form state.

export const EMPTY = {
  candidateName: '',
  email: '',
  role: '',
  seniority: 'Mid',
  // F7: coding task type — 'auto' (rule by level + position), 'dsa', 'project'.
  codingMode: 'auto',
  language: 'en',
  jd: '',
  requests: '',
  cvFile: null,
}

// Plan review page: how often to poll GET /interviews/{id} while background
// planning runs. The SSE plan_ready event triggers an immediate refetch —
// this interval is only the fallback for a dropped stream.
export const PLAN_POLL_MS = 5000

// D4: refine edits the plan only — the assignment is untouched. Regenerating
// the assignment is the separate action next to it, noted in the review UI.
export const ASSIGNMENT_NOTE =
  'Refine edits the plan only — the assignment is untouched. ' +
  'Use "Regenerate assignment" below to redesign the task.'
