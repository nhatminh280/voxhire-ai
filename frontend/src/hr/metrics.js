// Pipeline figures for the HR overview, computed from the case list (GET /api/cases) as the API sends it.
// Pure: no fetch, no clock (callers pass `now`). The definitions are the ones of the dashboard design:
//   - KPIs count activity in the period (created_at for new candidates, decided_at for hire/reject);
//   - the funnel, the position table and the integrity totals follow a cohort (cases created in the period);
//   - "needs you" and "upcoming" are work queues and ignore every filter;
//   - "in progress" is a snapshot (ignores the period, respects the position filter).
// Rates are null when their denominator is 0; medians are null with fewer than MIN_MEDIAN values (days to decision).

const DAY = 86400e3
const MIN_MEDIAN = 3
const ROUNDS = [[1, 'oa'], [2, 'screening'], [3, 'interview']]
const NOT_SENT = new Set(['not_set_up', 'ready'])
const NOT_ENTERED = new Set(['not_set_up', 'ready', 'canceled', 'skipped'])

export const NEED_CODES = [
  'evaluation_pending', 'reschedule_requested', 'expired', 'ai_needs_hr', 'decision_missing', 'awaiting_close',
  'outcome_mail_failed',
]

const ms = (iso) => (iso ? new Date(iso).getTime() : NaN)
const rate = (num, den) => (den > 0 ? num / den : null)
const round1 = (n) => Math.round(n * 10) / 10

function median(values) {
  if (!values.length) return null
  const v = [...values].sort((a, b) => a - b)
  const m = Math.floor(v.length / 2)
  return round1(v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2)
}

export const normPosition = (text) => String(text ?? '').trim().replace(/\s+/g, ' ').toLowerCase()
// The key a position is grouped and filtered by. A case without a position gets NO_POSITION, so that filter is not
// mistaken for "all positions" (the empty filter value).
export const NO_POSITION = '-'
export const positionKey = (text) => normPosition(text) || NO_POSITION

export function positionsOf(cases) {
  const map = new Map()
  for (const c of cases) {
    const key = positionKey(c.position)
    const e = map.get(key)
    if (e) e.count++
    else map.set(key, { key, label: c.position ?? '', count: 1 })
  }
  const last = (p) => (p.key === NO_POSITION ? 1 : 0) // "no position" after the named ones on a tie
  return [...map.values()].sort((a, b) => b.count - a.count || last(a) - last(b) || a.label.localeCompare(b.label))
}

export function windowOf(period, now) {
  if (period === 'all') return { from: null, prevFrom: null, to: now }
  const n = Number(period) * DAY
  return { from: new Date(now.getTime() - n), prevFrom: new Date(now.getTime() - 2 * n), to: now }
}

const sessionsOf = (c) => c.sessions || []
export const hasFailedRound = (c) => sessionsOf(c).some((s) => s.hr_decision === 'fail')
export const isDraft = (c) => sessionsOf(c).every((s) => NOT_SENT.has(s.state))
export const isInProgress = (c) => !c.completed_at && !isDraft(c) && !hasFailedRound(c)
const isHired = (c) => c.final_decision === 'hire' && !!c.completed_at
const isRejected = (c) => c.final_decision === 'reject' && !!c.completed_at

export function caseNeeds(c) {
  const out = [...(c.needs_action || [])]
  if (!c.completed_at && hasFailedRound(c)) out.push('awaiting_close')
  return out
}

// [from, to] inclusive; from = null means "since the beginning".
const within = (t, from, to) => !Number.isNaN(t) && (from === null || t >= from.getTime()) && t <= to.getTime()
const before = (t, from, prevFrom) => !Number.isNaN(t) && t >= prevFrom.getTime() && t < from.getTime()
const ofPosition = (cases, position) => (position ? cases.filter((c) => positionKey(c.position) === position) : cases)

function cohortOf(cases, { period, position, now }) {
  const { from, to } = windowOf(period, now)
  return ofPosition(cases, position).filter((c) => within(ms(c.created_at), from, to))
}

export function kpis(cases, { period, position, now }) {
  const cs = ofPosition(cases, position)
  const { from, prevFrom, to } = windowOf(period, now)
  const decidedIn = (pred) => cs.filter((c) => pred(c) && within(ms(c.decided_at), from, to))
  const hired = decidedIn(isHired)
  const rejected = decidedIn(isRejected)
  const days = [...hired, ...rejected].map((c) => (ms(c.decided_at) - ms(c.created_at)) / DAY).filter((d) => !Number.isNaN(d))
  const prev = (pick) => (from === null ? null : cs.filter((c) => before(pick(c), from, prevFrom)).length)
  return {
    newCount: cs.filter((c) => within(ms(c.created_at), from, to)).length,
    newPrev: prev((c) => ms(c.created_at)),
    inProgress: cs.filter(isInProgress).length,
    drafts: cs.filter((c) => !c.completed_at && isDraft(c)).length,
    hired: hired.length,
    hiredPrev: prev((c) => (isHired(c) ? ms(c.decided_at) : NaN)),
    rejected: rejected.length,
    offerRate: rate(hired.length, hired.length + rejected.length),
    medianDaysToDecision: days.length >= MIN_MEDIAN ? median(days) : null,
  }
}

export function funnel(cases, filters) {
  const cohort = cohortOf(cases, filters)
  const rounds = ROUNDS.map(([order, type]) => {
    const ss = cohort.map((c) => sessionsOf(c).find((s) => s.order === order)).filter(Boolean)
    const entered = ss.filter((s) => !NOT_ENTERED.has(s.state))
    const decided = (d) => entered.filter((s) => s.state === 'done' && s.hr_decision === d)
    const passed = decided('pass').length
    const failed = decided('fail').length
    const days = entered.filter((s) => s.state === 'done' && ['pass', 'fail'].includes(s.hr_decision))
      .map((s) => (ms(s.hr_decided_at) - ms(s.started_at || s.scheduled_at)) / DAY)
      .filter((d) => !Number.isNaN(d))
    return {
      order, type, entered: entered.length, passed, failed, waiting: entered.length - passed - failed,
      skipped: ss.filter((s) => s.state === 'skipped').length, canceled: ss.filter((s) => s.state === 'canceled').length,
      passRate: rate(passed, passed + failed), medianDays: median(days),
    }
  })
  return { cohort: cohort.length, rounds, hired: cohort.filter(isHired).length }
}

export function byPosition(cases, { period, now }) {
  const cohort = cohortOf(cases, { period, position: '', now })
  return positionsOf(cohort).map(({ key, label }) => {
    const cs = cohort.filter((c) => positionKey(c.position) === key)
    const hired = cs.filter(isHired).length
    const rejected = cs.filter(isRejected).length
    const scores = cs.flatMap((c) => sessionsOf(c).map((s) => s.score)).filter((s) => typeof s === 'number')
    return {
      key, label, candidates: cs.length, inProgress: cs.filter(isInProgress).length, hired, rejected,
      offerRate: rate(hired, hired + rejected),
      avgScore: scores.length ? round1(scores.reduce((a, b) => a + b, 0) / scores.length) : null,
    }
  })
}

export function integrityTotals(cases, filters) {
  const t = { confirmed: 0, unreviewed: 0 }
  for (const c of cohortOf(cases, filters)) {
    t.confirmed += c.integrity?.confirmed || 0
    t.unreviewed += c.integrity?.unreviewed || 0
  }
  return t
}

export function needsYou(cases) {
  const n = Object.fromEntries(NEED_CODES.map((k) => [k, 0]))
  for (const c of cases) for (const code of new Set(caseNeeds(c))) if (code in n) n[code]++
  return n
}

export function upcoming(cases, now, { days = 7, max = 6 } = {}) {
  const lo = now.getTime(), hi = lo + days * DAY
  return cases.flatMap((c) => sessionsOf(c)
    .filter((s) => s.state === 'invited' && ms(s.scheduled_at) >= lo && ms(s.scheduled_at) < hi)
    .map((s) => ({ case_id: c.id, name: c.candidate_name, order: s.order, type: s.type, at: s.scheduled_at })))
    .sort((a, b) => ms(a.at) - ms(b.at))
    .slice(0, max)
}
