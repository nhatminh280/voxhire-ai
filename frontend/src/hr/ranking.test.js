import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hasKey } from '../lib/i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'
import {
  FLAGS, NOTE_CODES, SKILL_STATES, WARNINGS, filterMustHave, joinRanking, parseSchools, pct, points, sameCriteria,
  setWeight, snapWeights, visiblePicks, weightPct,
} from './ranking.js'

const W = { interview: 0.55, oa: 0.2, cv_fit: 0.25 }

test('weights show as whole percentages that add up to 100', () => {
  assert.deepEqual(weightPct(W), { interview: 55, oa: 20, cv_fit: 25 })
  assert.deepEqual(weightPct({ interview: 1, oa: 1, cv_fit: 1 }), { interview: 33, oa: 33, cv_fit: 34 })
})

test('moving one weight shares the rest between the others by their size', () => {
  assert.deepEqual(weightPct(setWeight(W, 'interview', 75)), { interview: 75, oa: 11, cv_fit: 14 })
  const w = setWeight(W, 'oa', 0)
  assert.equal(w.oa, 0)
  assert.ok(Math.abs(w.interview + w.oa + w.cv_fit - 1) < 1e-9)
})

test('the rest is split evenly when the others are both zero', () => {
  assert.deepEqual(weightPct(setWeight({ interview: 1, oa: 0, cv_fit: 0 }, 'interview', 40)), { interview: 40, oa: 30, cv_fit: 30 })
})

test('a weight is kept between 0 and 100', () => {
  assert.deepEqual(weightPct(setWeight(W, 'cv_fit', 140)), { interview: 0, oa: 0, cv_fit: 100 })
  assert.deepEqual(weightPct(setWeight(W, 'cv_fit', -5)).cv_fit, 0)
})

test('school list: one per line, trimmed, no blanks or repeats, at most 50', () => {
  assert.deepEqual(parseSchools(' HUST \n\nĐại học  Bách khoa\nhust\nFPT University '), ['HUST', 'Đại học Bách khoa', 'FPT University'])
  assert.equal(parseSchools(Array.from({ length: 60 }, (_, i) => `S${i}`).join('\n')).length, 50)
})

test('components and boosts read as points out of 100', () => {
  assert.equal(pct(0.784), 78)
  assert.equal(pct(null), null)
  assert.equal(points(0.04), 4)
  assert.equal(points(undefined), 0)
})

test('the must-have filter hides only those known to miss one', () => {
  const items = [{ case_id: 'a', meets_must_have: true }, { case_id: 'b', meets_must_have: false }, { case_id: 'c', meets_must_have: null }]
  assert.deepEqual(filterMustHave(items, true).map((i) => i.case_id), ['a', 'c'])
  assert.equal(filterMustHave(items, false).length, 3)
})

test('the ranking joins its cases and drops unknown ones', () => {
  const cases = [{ id: 'a', candidate_name: 'An' }, { id: 'b', candidate_name: 'Bình' }]
  const res = { items: [{ case_id: 'b', rank: 1, near_tie_with: ['a', 'x'] }, { case_id: 'x', rank: 2 }, { case_id: 'a', rank: 3 }] }
  const out = joinRanking(res, cases)
  assert.deepEqual(out.map((i) => [i.case_id, i.name, i.rank]), [['b', 'Bình', 1], ['a', 'An', 2]])
  assert.deepEqual(out[0].near_tie_names, ['An'])
})

test('criteria compare by value', () => {
  const a = { weights: W, school: { enabled: false, top_schools: [], boost: 0.04 }, custom: { enabled: false, text: '', boost: 0.05 } }
  assert.equal(sameCriteria(a, JSON.parse(JSON.stringify(a))), true)
  assert.equal(sameCriteria(a, { ...a, weights: { ...W, oa: 0.3 } }), false)
})

test('every flag, warning, skill state and status note has en and vi text', () => {
  const keys = [
    ...FLAGS.map((f) => `rank.flag.${f}`), ...WARNINGS.map((w) => `rank.warn.${w}`),
    ...SKILL_STATES.map((s) => `rank.skill.${s}`), ...NOTE_CODES.map((c) => `rank.note.${c}`),
  ]
  const missing = ['en', 'vi'].flatMap((l) => keys.filter((k) => !hasKey({ en, vi }, l, k)).map((k) => `${l}:${k}`))
  assert.deepEqual(missing, [])
})

test('a school name is cut to 200 characters', () => {
  assert.equal(parseSchools('x'.repeat(250))[0].length, 200)
})

test('weights dragged back to the defaults are the defaults again', () => {
  const back = setWeight(setWeight(W, 'interview', 75), 'interview', 55)
  assert.deepEqual(snapWeights(back), W)
})

test('only picks still on screen count for the compare', () => {
  const items = [{ case_id: 'a' }, { case_id: 'c' }]
  assert.deepEqual(visiblePicks(['a', 'b'], items), ['a'])
  assert.deepEqual(visiblePicks(['c', 'a'], items), ['c', 'a'])
})
