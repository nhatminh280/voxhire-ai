// New-interview page: HR's interview checklist (issue 4A). Form-side shape;
// utils/interviewConfig.js turns it into the backend InterviewConfig. Every
// default means "let the planner decide", so an untouched checklist sends
// nothing at all.
export const DEFAULT_CONFIG = {
  includeIntro: true,
  includeWrapup: true,
  qaQuestions: 'auto', // 'auto' | '1'..'6'
  duration: 'auto', // 'auto' | minutes as a string
  focusAreas: [],
  mustAsk: [],
}

// Backend limits (InterviewConfig): keep in sync.
export const MAX_FOCUS_AREAS = 6
export const MAX_MUST_ASK = 5
export const QA_COUNTS = ['2', '3', '4', '5', '6']
export const DURATIONS = ['30', '45', '60', '75', '90']

// Ready-made focus areas HR can tick; custom ones can be typed in too.
export const FOCUS_OPTIONS = [
  'Technical depth',
  'System design',
  'Problem solving',
  'Code quality',
  'Communication',
  'Teamwork',
  'Ownership',
  'Learning ability',
  'Leadership',
]

// One-click starting points; HR can still edit every field afterwards.
export const PRESETS = [
  { id: 'standard', label: 'Standard', config: DEFAULT_CONFIG },
  {
    id: 'technical',
    label: 'Technical deep-dive',
    config: {
      ...DEFAULT_CONFIG,
      qaQuestions: '5',
      focusAreas: ['Technical depth', 'System design', 'Problem solving'],
    },
  },
  {
    id: 'behavioral',
    label: 'Behavioral & culture',
    config: {
      ...DEFAULT_CONFIG,
      qaQuestions: '4',
      focusAreas: ['Communication', 'Teamwork', 'Ownership'],
    },
  },
  {
    id: 'quick',
    label: 'Quick screen',
    config: {
      ...DEFAULT_CONFIG,
      includeIntro: false,
      includeWrapup: false,
      qaQuestions: '2',
      duration: '30',
    },
  },
]

// New-interview page: the empty form state.

export const EMPTY = {
  candidateName: '',
  email: '',
  role: '',
  seniority: 'Mid',
  language: 'en',
  jd: '',
  requests: '',
  cvFile: null,
  // Structure v2 (utils/interviewStructure.js): the five parts; filled in
  // by Interview.jsx with defaultStructure() (kept out of this constant so
  // the form never shares one mutable object).
  structure: null,
  focusAreas: [],
}

// Plan review page: how often to poll GET /interviews/{id} while background
// planning runs. The SSE plan_ready event triggers an immediate refetch —
// this interval is only the fallback for a dropped stream.
export const PLAN_POLL_MS = 5000

// D4: refine edits the plan only — the assignment is untouched. Regenerating
// the assignment is the separate action next to it, noted in the review UI.
export const ASSIGNMENT_NOTE =
  'Refine edits the plan only — the test is untouched. Edit any part of the test above, ' +
  'or use "Regenerate assignment" below to redesign it. Both lock at approval.'
