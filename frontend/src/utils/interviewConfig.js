// HR interview checklist (issue 4A): form state <-> backend InterviewConfig.
//
// The form keeps a camelCase shape with 'auto' sentinels (constants/
// interview.js DEFAULT_CONFIG); the backend takes a snake_case JSON object
// where a missing key means "let the planner decide". toApiConfig sends only
// what HR actually changed, so an untouched checklist sends nothing.

import { MAX_FOCUS_AREAS, MAX_MUST_ASK } from '../constants/interview.js'

// Trimmed, non-blank, first occurrence wins (case-insensitive) — the same
// normalization the backend applies.
export function cleanList(list) {
  const seen = new Set()
  const out = []
  for (const raw of list || []) {
    const text = String(raw ?? '').trim()
    const key = text.toLowerCase()
    if (!text || seen.has(key)) continue
    seen.add(key)
    out.push(text)
  }
  return out
}

function positiveInt(value) {
  const n = Number.parseInt(value, 10)
  return Number.isFinite(n) && n > 0 ? n : null
}

export function toApiConfig(config) {
  if (!config) return null
  const out = {}
  if (config.includeIntro === false) out.include_intro = false
  if (config.includeWrapup === false) out.include_wrapup = false
  const qa = positiveInt(config.qaQuestions)
  if (qa) out.qa_questions = qa
  const duration = positiveInt(config.duration)
  if (duration) out.duration_minutes = duration
  const focus = cleanList(config.focusAreas).slice(0, MAX_FOCUS_AREAS)
  if (focus.length) out.focus_areas = focus
  const mustAsk = cleanList(config.mustAsk).slice(0, MAX_MUST_ASK)
  if (mustAsk.length) out.must_ask = mustAsk
  return Object.keys(out).length ? out : null
}

// The preset whose choices equal the form's, or null (HR customised it).
export function matchingPreset(config, presets) {
  const key = JSON.stringify(toApiConfig(config))
  return presets.find((p) => JSON.stringify(toApiConfig(p.config)) === key) || null
}

// Add or remove one focus area (case-insensitive), capped at the backend max.
export function toggleFocus(config, area) {
  const current = config.focusAreas || []
  const has = current.some((a) => a.toLowerCase() === area.toLowerCase())
  if (has) {
    return {
      ...config,
      focusAreas: current.filter((a) => a.toLowerCase() !== area.toLowerCase()),
    }
  }
  if (cleanList(current).length >= MAX_FOCUS_AREAS) return config
  return { ...config, focusAreas: [...current, area.trim()] }
}

// Read-only summary of a stored config (the backend's snake_case dict) for
// the plan review page: [{ label, value }] rows, [] when there is none.
const PART_NAMES = {
  intro: 'Warm-up',
  technical: 'Technical',
  behavioral: 'Behavioural',
  assignment: 'Test',
  candidate_questions: "Candidate's questions",
}

// Structure v2 (create form): one row per part, in run order.
function summarizeSections(config) {
  const rows = []
  const sections = config.sections
  for (const [key, name] of Object.entries(PART_NAMES)) {
    const part = sections[key]
    if (!part) continue
    if (part.enabled === false) {
      rows.push({ label: name, value: 'not in this interview' })
      continue
    }
    const bits = []
    if (part.minutes) bits.push(`${part.minutes} min`)
    if (part.questions?.length) bits.push(`${part.questions.length} of your questions`)
    if (typeof part.ai_questions === 'number') bits.push(`AI adds ${part.ai_questions}`)
    if (part.facts?.length) bits.push(`${part.facts.length} facts`)
    if (key === 'assignment') {
      if (part.kind && part.kind !== 'auto') bits.push(part.kind === 'cognitive' ? 'quiz' : 'coding')
      if (part.coding_mode && part.coding_mode !== 'auto') bits.push(part.coding_mode.toUpperCase())
      if (part.count) bits.push(`${part.count} items`)
      if (part.difficulty && part.difficulty !== 'auto') bits.push(part.difficulty)
    }
    rows.push({ label: name, value: bits.join(' · ') || 'on' })
  }
  if (config.focus_areas?.length) rows.push({ label: 'Focus areas', value: config.focus_areas.join(', ') })
  return rows
}

export function summarizeConfig(config) {
  if (!config) return []
  if (config.sections) return summarizeSections(config)
  const rows = []
  const off = []
  if (config.include_intro === false) off.push('opening')
  if (config.include_wrapup === false) off.push('wrap-up')
  if (off.length) rows.push({ label: 'Skipped sections', value: off.join(', ') })
  if (config.qa_questions) {
    rows.push({ label: 'Core Q&A', value: `${config.qa_questions} questions` })
  }
  if (config.duration_minutes) {
    rows.push({ label: 'Duration', value: `${config.duration_minutes} min` })
  }
  if (config.focus_areas?.length) {
    rows.push({ label: 'Focus areas', value: config.focus_areas.join(', ') })
  }
  if (config.must_ask?.length) {
    rows.push({
      label: 'Must-ask',
      value: `${config.must_ask.length} question${config.must_ask.length > 1 ? 's' : ''}`,
    })
  }
  return rows
}
