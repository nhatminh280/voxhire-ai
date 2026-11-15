// A case's sessions as a pipeline: OA → Screening (AI | Human) → Technical
// (SOW-00 §2b). Pure helpers shared by the case list and the case page.
import { STATUS_MAP } from '../constants/result.js'

export const SESSION_TYPES = [
  { id: 'oa', label: 'OA' },
  { id: 'screening', label: 'Screening' },
  { id: 'technical', label: 'Technical' },
]
const TYPE_LABEL = Object.fromEntries(SESSION_TYPES.map((t) => [t.id, t.label]))
const MODE_LABEL = { proctored: 'Proctored', ai_led: 'AI', human_led: 'Human' }

// The only allowed (type, mode) pairs — mirrors the backend CHECK.
export const ALLOWED_MODES = {
  oa: ['proctored'],
  screening: ['ai_led', 'human_led'],
  technical: ['human_led'],
}

export function modeLabel(mode) {
  return MODE_LABEL[mode] ?? mode
}

export function sessionLabel(s) {
  const base = TYPE_LABEL[s.type] ?? s.type
  return s.type === 'screening' ? `${base} · ${modeLabel(s.mode)}` : base
}

export function statusLabel(status) {
  return STATUS_MAP[status] ?? status
}

// CSS modifier of the existing .badge styles ("In Progress" → "in-progress").
export function badgeClass(status) {
  return `badge--${statusLabel(status).toLowerCase().replace(' ', '-')}`
}

export function pipelineOf(sessions = []) {
  return [...sessions]
    .sort((a, b) => a.order - b.order)
    .map((s) => ({ ...s, label: sessionLabel(s) }))
}

// Where HR sets a session up: the first one still uses the plan review page.
export function setupPath(caseId, s) {
  return s.order === 1 ? `/plan/${caseId}` : `/sessions/${s.id}/setup`
}

export function canWatchLive(s) {
  return s.status === 'scheduled' || s.status === 'in_progress'
}
