import { test } from 'node:test'
import assert from 'node:assert/strict'
import { filterCases, latestScore, sortCases } from './caseTable.js'
import { NO_POSITION } from './metrics.js'

const ses = (order, score, extra = {}) => ({ order, score, state: 'done', hr_decision: 'pass', ...extra })
const mk = (id, extra = {}) => ({ id, candidate_name: id, position: 'Backend Dev', created_at: '2026-12-01T00:00:00Z', completed_at: null, needs_action: [], sessions: [], ...extra })

test('latestScore takes the furthest scored round', () => {
  assert.equal(latestScore(mk('a', { sessions: [ses(1, 80), ses(2, 72), ses(3, null)] })), 72)
  assert.equal(latestScore(mk('b')), null)
})

test('sortCases by score keeps missing scores last in both directions', () => {
  const cs = [mk('none'), mk('low', { sessions: [ses(1, 40)] }), mk('high', { sessions: [ses(1, 90)] })]
  assert.deepEqual(sortCases(cs, 'score', 'desc').map((c) => c.id), ['high', 'low', 'none'])
  assert.deepEqual(sortCases(cs, 'score', 'asc').map((c) => c.id), ['low', 'high', 'none'])
  assert.deepEqual(cs.map((c) => c.id), ['none', 'low', 'high']) // input untouched
})

test('sortCases by name follows Vietnamese order', () => {
  const cs = [mk('Bình'), mk('Ánh'), mk('An')]
  assert.deepEqual(sortCases(cs, 'name', 'asc').map((c) => c.id), ['An', 'Ánh', 'Bình'])
})

test('sortCases by created, newest first', () => {
  const cs = [mk('old', { created_at: '2026-11-01T00:00:00Z' }), mk('new', { created_at: '2026-12-10T00:00:00Z' })]
  assert.deepEqual(sortCases(cs, 'created', 'desc').map((c) => c.id), ['new', 'old'])
})

test('filterCases by need and position', () => {
  const failed = mk('failed', { sessions: [ses(1, 30, { hr_decision: 'fail' })] })
  const ok = mk('ok', { position: 'QA', needs_action: ['evaluation_pending'] })
  assert.deepEqual(filterCases([failed, ok], { need: 'awaiting_close' }).map((c) => c.id), ['failed'])
  assert.deepEqual(filterCases([failed, ok], { need: 'evaluation_pending' }).map((c) => c.id), ['ok'])
  assert.deepEqual(filterCases([mk('x', { position: 'Backend Dev ' }), ok], { position: 'backend dev' }).map((c) => c.id), ['x'])
  assert.equal(filterCases([failed, ok], {}).length, 2)
})

test('filterCases by "no position"', () => {
  assert.deepEqual(filterCases([mk('a', { position: '' }), mk('b'), mk('c', { position: null })], { position: NO_POSITION }).map((c) => c.id), ['a', 'c'])
})
