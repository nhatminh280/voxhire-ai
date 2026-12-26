import { test } from 'node:test'
import assert from 'node:assert/strict'
import { rankByScores, RECOMMEND_API, topCandidates } from './recommend.js'

let seq = 0
const ses = (order, score, extra = {}) => ({ order, type: ['oa', 'screening', 'interview'][order - 1], state: 'done', hr_decision: 'pass', score, ...extra })
const mk = (scores, extra = {}) => {
  seq++
  return {
    id: `c${seq}`, candidate_name: `Cand ${seq}`, position: 'Backend Dev', created_at: `2026-12-${String(10 + (seq % 10)).padStart(2, '0')}T00:00:00Z`,
    completed_at: null, final_decision: null, sessions: scores.map((s, i) => ses(i + 1, s)), ...extra,
  }
}

test('the panel asks the recommendations route', () => assert.equal(RECOMMEND_API, '/recommendations'))

test('ranks by furthest round then its score', () => {
  const a = mk([90])
  const b = mk([60, 70])
  const c = mk([80, 75])
  const items = rankByScores([a, b, c], 'backend dev')
  assert.deepEqual(items.map((i) => i.case_id), [c.id, b.id, a.id])
  assert.deepEqual(items[0], {
    case_id: c.id, name: c.candidate_name, position: 'Backend Dev', score: 75, stage_order: 2,
    phase_scores: [{ order: 1, score: 80 }, { order: 2, score: 75 }], reasons: [],
  })
})

test('ties go to the earlier candidate', () => {
  const late = mk([70], { created_at: '2026-12-15T00:00:00Z' })
  const early = mk([70], { created_at: '2026-12-01T00:00:00Z' })
  assert.deepEqual(rankByScores([late, early], 'backend dev').map((i) => i.case_id), [early.id, late.id])
})

test('excludes rejected, failed-round, unscored and other positions', () => {
  const rejected = mk([95], { completed_at: '2026-12-16T00:00:00Z', final_decision: 'reject' })
  const failed = mk([90, 40])
  failed.sessions[1].hr_decision = 'fail'
  const unscored = mk([null])
  const other = mk([99], { position: 'QA' })
  const hired = mk([85, 80, 88], { completed_at: '2026-12-16T00:00:00Z', final_decision: 'hire' })
  const items = rankByScores([rejected, failed, unscored, other, hired], 'backend dev')
  assert.deepEqual(items.map((i) => i.case_id), [hired.id])
})

test('k limits the list', () => {
  const cs = Array.from({ length: 7 }, (_, i) => mk([50 + i]))
  assert.equal(rankByScores(cs, 'backend dev').length, 5)
  assert.equal(rankByScores(cs, 'backend dev', 3).length, 3)
})

test('no api → scores without calling fetcher', async () => {
  let called = 0
  const cs = [mk([80])]
  const r = await topCandidates({ cases: cs, position: 'backend dev', api: null, fetcher: async () => { called++ } })
  assert.equal(called, 0)
  assert.equal(r.source, 'scores')
  assert.deepEqual(r.items, rankByScores(cs, 'backend dev'))
})

test('api failure falls back', async () => {
  const cs = [mk([80]), mk([60, 65])]
  const r = await topCandidates({ cases: cs, position: 'backend dev', api: '/recommendations', fetcher: async () => { throw new Error('502') } })
  assert.equal(r.source, 'scores')
  assert.deepEqual(r.items, rankByScores(cs, 'backend dev'))
})

test('unknown ids are dropped', async () => {
  const real = mk([70, 72])
  let asked = null
  const r = await topCandidates({
    cases: [real], position: 'backend dev', k: 3, api: '/recommendations',
    fetcher: async (p) => { asked = p; return { items: [{ case_id: 'x', score: 90, reasons: ['r'] }, { case_id: real.id, score: 80, reasons: ['fit'] }] } },
  })
  assert.equal(asked, '/recommendations?position=backend%20dev&k=3')
  assert.equal(r.source, 'ai')
  assert.equal(r.items.length, 1)
  assert.equal(r.items[0].case_id, real.id)
  assert.equal(r.items[0].name, real.candidate_name)
  assert.equal(r.items[0].score, 80)
  assert.deepEqual(r.items[0].reasons, ['fit'])
  assert.equal(r.items[0].stage_order, 2)
})

test('an answer with no known case falls back to scores', async () => {
  const cs = [mk([80]), mk([60, 65])]
  const r = await topCandidates({
    cases: cs, position: 'backend dev', api: '/recommendations',
    fetcher: async () => ({ items: [{ case_id: 'gone', score: 90, reasons: [] }], pending: false }),
  })
  assert.equal(r.source, 'scores')
  assert.deepEqual(r.items, rankByScores(cs, 'backend dev'))
})

test('pending, computed_at and at most 3 reasons come through', async () => {
  const c = mk([70])
  const r = await topCandidates({
    cases: [c], position: 'backend dev', api: '/recommendations',
    fetcher: async () => ({ items: [{ case_id: c.id, score: 81, reasons: ['a', 'b', 'c', 'd', 5] }], pending: true, computed_at: '2026-12-20T10:00:00Z' }),
  })
  assert.equal(r.source, 'ai')
  assert.equal(r.pending, true)
  assert.equal(r.computed_at, '2026-12-20T10:00:00Z')
  assert.deepEqual(r.items[0].reasons, ['a', 'b', 'c'])
})
