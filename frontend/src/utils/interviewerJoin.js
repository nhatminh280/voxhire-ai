// The interviewer link page (SOW-13 B3, /join/:id): what it shows for a
// session and the name typed to join. Same name rules as the backend
// (people_service.join_name). Pure — no imports — so node:test can load it.

export const NAME_MAX = 60
export const NAME_KEY = 'vh-iv-name'  // localStorage: the name typed last time

// Trimmed, inner spaces collapsed.
export function cleanName(raw) {
  return String(raw ?? '').trim().replace(/\s+/g, ' ')
}

// null when the name is usable, else what to fix. A link holder must type
// one; the HR owner may leave it empty (the login name is used).
export function nameError(raw, { required = true } = {}) {
  const name = cleanName(raw)
  if (!name) return required ? 'Enter your name to join.' : null
  if (name.length > NAME_MAX) return `Use at most ${NAME_MAX} characters.`
  return null
}

const PHASES = {
  'oa/proctored': 'Online assessment',
  'screening/ai_led': 'Screening (AI interviewer)',
  'screening/human_led': 'Screening',
  'technical/human_led': 'Technical interview',
}

export function phaseLabel(type, mode) {
  return PHASES[`${type}/${mode}`] ?? 'Interview'
}

// What the interviewer does in the call (D19): an AI-led session is watched
// unseen; in a human-led one they are the interviewer.
export function roleHint(mode) {
  return mode === 'human_led'
    ? 'You lead this interview: your camera and microphone are on.'
    : 'The AI asks the questions. You watch without being seen or heard.'
}

// 'open' (may join) | 'not_scheduled' | 'canceled' | 'ended', by session status.
export function joinState(status) {
  if (status === 'scheduled' || status === 'in_progress') return 'open'
  if (status === 'draft' || status === 'created') return 'not_scheduled'
  if (status === 'canceled') return 'canceled'
  return 'ended'
}

// Why the session could not be loaded: 'invalid' (bad or expired link),
// 'missing' (no such interview) or 'error' (anything else, worth a retry).
export function loadProblem(status) {
  if (status === 401 || status === 403) return 'invalid'
  if (status === 404) return 'missing'
  return 'error'
}
