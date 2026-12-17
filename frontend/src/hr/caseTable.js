// Candidate list as a table: the latest score of a case, sorting, and the filters the overview links to
// (/interviews?need=<code>&position=<key>). Pure; the page keeps sort and filters in the URL.
import { caseNeeds, normPosition } from './metrics.js'

export function latestScore(c) {
  const ss = (c.sessions || []).filter((s) => typeof s.score === 'number')
  return ss.length ? ss.reduce((a, b) => (b.order > a.order ? b : a)).score : null
}

const KEYS = {
  name: (c) => c.candidate_name || '',
  score: latestScore,
  created: (c) => (c.created_at ? new Date(c.created_at).getTime() : null),
}

// Stable; a missing value (no score, no date) goes last whatever the direction.
export function sortCases(cases, key, dir) {
  const get = KEYS[key] || KEYS.created
  const sign = dir === 'asc' ? 1 : -1
  return cases.map((c, i) => ({ c, i, v: get(c) })).sort((a, b) => {
    if (a.v === null && b.v === null) return a.i - b.i
    if (a.v === null) return 1
    if (b.v === null) return -1
    const d = typeof a.v === 'string' ? a.v.localeCompare(b.v, 'vi') : a.v - b.v
    return d * sign || a.i - b.i
  }).map((x) => x.c)
}

export function filterCases(cases, { need, position } = {}) {
  return cases.filter((c) => (!need || caseNeeds(c).includes(need)) && (!position || normPosition(c.position) === position))
}
