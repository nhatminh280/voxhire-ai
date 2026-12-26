// The ranking page's logic (backend/app/recommend.py, #89/#90): HR's criteria of a position, the full AI ranking and
// the A/B compare. The page (Ranking.jsx) renders what these return.
export const RANKING_API = '/recommendations/ranking'
export const CRITERIA_API = '/recommendations/criteria'
export const COMPARE_API = '/recommendations/compare'
export const REFRESH_API = '/recommendations/refresh'

export const WEIGHT_KEYS = ['interview', 'oa', 'cv_fit']
export const FLAGS = ['oa_missing', 'interview_missing', 'school_not_found', 'cv_fit_missing', 'evidence_missing', 'not_final_stage']
export const WARNINGS = ['mixed_grader_versions', 'mixed_stages', 'must_have_unavailable']
export const SKILL_STATES = ['evidenced', 'listed_only', 'absent']
// why the page shows the round-score list instead of the AI ranking (the backend's error detail)
export const NOTE_CODES = ['recommendations_pending', 'ai_off', 'other']
export const MAX_SCHOOLS = 50
const MAX_SCHOOL_CHARS = 200

const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x))

// Whole percentages that add up to 100 (largest remainder; a tie goes to the later key).
export function weightPct(w) {
  const sum = WEIGHT_KEYS.reduce((s, k) => s + (w[k] || 0), 0) || 1
  const raw = WEIGHT_KEYS.map((k) => ((w[k] || 0) / sum) * 100)
  const out = raw.map(Math.floor)
  const order = raw.map((r, i) => [r - Math.floor(r), i]).sort((a, b) => b[0] - a[0] || b[1] - a[1])
  for (let left = 100 - out.reduce((s, x) => s + x, 0), j = 0; left > 0; left--, j++) out[order[j % 3][1]]++
  return Object.fromEntries(WEIGHT_KEYS.map((k, i) => [k, out[i]]))
}

// Set one weight to `p` percent; the other two share the rest by their current size (evenly when both are zero).
export function setWeight(w, key, p) {
  const v = clamp(p, 0, 100) / 100
  const others = WEIGHT_KEYS.filter((k) => k !== key)
  const sum = others.reduce((s, k) => s + (w[k] || 0), 0)
  const out = { [key]: v }
  for (const k of others) out[k] = sum > 0 ? ((w[k] || 0) / sum) * (1 - v) : (1 - v) / 2
  return out
}

// Four decimals: dragging the sliders back to the defaults gives the defaults again, not float noise.
export const snapWeights = (w) => Object.fromEntries(WEIGHT_KEYS.map((k) => [k, Math.round((w[k] || 0) * 10000) / 10000]))

export const visiblePicks = (picked, items) => picked.filter((id) => items.some((i) => i.case_id === id))

export function parseSchools(text) {
  const out = []
  for (const line of String(text || '').split('\n')) {
    const s = line.split(/\s+/).filter(Boolean).join(' ').slice(0, MAX_SCHOOL_CHARS).trim()
    if (s && !out.some((x) => x.toLowerCase() === s.toLowerCase())) out.push(s)
  }
  return out.slice(0, MAX_SCHOOLS)
}

export const pct = (x) => (typeof x === 'number' ? Math.round(x * 100) : null)
export const points = (b) => (typeof b === 'number' ? Math.round(b * 100) : 0)

export const filterMustHave = (items, on) => (on ? items.filter((i) => i.meets_must_have !== false) : items)

export function joinRanking(res, cases) {
  const byId = new Map(cases.map((c) => [c.id, c]))
  return (res?.items || []).filter((x) => byId.has(x.case_id)).map((x, i) => ({
    ...x, rank: i + 1, name: byId.get(x.case_id).candidate_name,
    near_tie_names: (x.near_tie_with || []).filter((id) => byId.has(id)).map((id) => byId.get(id).candidate_name),
  }))
}

const norm = (c) => JSON.stringify({
  weights: WEIGHT_KEYS.map((k) => +(c?.weights?.[k] ?? 0).toFixed(4)),
  school: [!!c?.school?.enabled, c?.school?.top_schools || [], +(c?.school?.boost ?? 0).toFixed(4)],
  custom: [!!c?.custom?.enabled, c?.custom?.text || '', +(c?.custom?.boost ?? 0).toFixed(4)],
})
export const sameCriteria = (a, b) => norm(a) === norm(b)
