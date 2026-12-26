// Top candidates of a position for the HR overview.
//
// The panel asks the backend for the AI recommendation of the position (backend/app/recommend.py, #89):
//
//   GET /api{RECOMMEND_API}?position=<normalised position>&k=<k>
//   → { items: [{ case_id: string, score: number (0–100), reasons: string[] }], computed_at, pending }   (best first)
//
// Each answer item is joined with its case from the list (unknown ids are dropped) and keeps the API's order
// (source 'ai'; pending = the backend is ranking newer data). Any error, or an answer with no known case, falls back
// to the ranking by round scores the case list already carries (source 'scores'), so the panel never breaks on the API.
import { hasFailedRound, positionKey } from './metrics.js'

export const RECOMMEND_API = '/recommendations'
const MAX_REASONS = 3

const scored = (c) => (c.sessions || []).filter((s) => typeof s.score === 'number').sort((a, b) => a.order - b.order)
const eligible = (c) => (c.completed_at ? c.final_decision === 'hire' : !hasFailedRound(c))

function itemOf(c, extra = {}) {
  const ss = scored(c)
  const top = ss[ss.length - 1]
  return {
    case_id: c.id, name: c.candidate_name, position: c.position, score: top ? top.score : null,
    stage_order: top ? top.order : null, phase_scores: ss.map((s) => ({ order: s.order, score: s.score })),
    reasons: [], ...extra,
  }
}

// Furthest scored round first, then that round's score, then the earlier candidate.
export function rankByScores(cases, position, k = 5) {
  return cases
    .filter((c) => positionKey(c.position) === position && eligible(c) && scored(c).length)
    .map((c) => ({ c, it: itemOf(c) }))
    .sort((a, b) => b.it.stage_order - a.it.stage_order || b.it.score - a.it.score
      || new Date(a.c.created_at).getTime() - new Date(b.c.created_at).getTime())
    .slice(0, k)
    .map(({ it }) => it)
}

export async function topCandidates({ cases, position, k = 5, fetcher, api = RECOMMEND_API }) {
  if (api) {
    try {
      const res = await fetcher(`${api}?position=${encodeURIComponent(position)}&k=${k}`)
      const byId = new Map(cases.map((c) => [c.id, c]))
      const items = (res?.items || []).filter((x) => byId.has(x.case_id)).slice(0, k)
        .map((x) => itemOf(byId.get(x.case_id), {
          score: x.score, reasons: Array.isArray(x.reasons) ? x.reasons.filter((r) => typeof r === 'string').slice(0, MAX_REASONS) : [],
        }))
      if (items.length) return { source: 'ai', items, pending: !!res.pending, computed_at: res.computed_at || null }
    } catch {
      // fall through to the score ranking
    }
  }
  return { source: 'scores', items: rankByScores(cases, position, k) }
}
