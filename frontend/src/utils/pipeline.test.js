import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  ALLOWED_MODES, badgeClass, canWatchLive, pipelineOf, sessionLabel, setupPath,
} from './pipeline.js'

describe('pipeline', () => {
  it('labels sessions by type, screening with its mode', () => {
    assert.equal(sessionLabel({ type: 'oa', mode: 'proctored' }), 'OA')
    assert.equal(sessionLabel({ type: 'screening', mode: 'ai_led' }), 'Screening · AI')
    assert.equal(sessionLabel({ type: 'screening', mode: 'human_led' }), 'Screening · Human')
    assert.equal(sessionLabel({ type: 'technical', mode: 'human_led' }), 'Technical')
  })

  it('orders sessions and keeps their fields', () => {
    const out = pipelineOf([{ id: 'b', order: 2, type: 'technical' }, { id: 'a', order: 1, type: 'oa' }])
    assert.deepEqual(out.map((s) => [s.id, s.label]), [['a', 'OA'], ['b', 'Technical']])
  })

  it('maps statuses to the existing badge styles', () => {
    assert.equal(badgeClass('in_progress'), 'badge--in-progress')
    assert.equal(badgeClass('draft'), 'badge--draft')
  })

  it('sends the first session to plan review, others to session setup', () => {
    assert.equal(setupPath('c1', { id: 'c1', order: 1 }), '/plan/c1')
    assert.equal(setupPath('c1', { id: 's2', order: 2 }), '/sessions/s2/setup')
  })

  it('allows only the agreed type/mode pairs', () => {
    assert.deepEqual(ALLOWED_MODES.technical, ['human_led'])
    assert.ok(!ALLOWED_MODES.oa.includes('ai_led'))
  })

  it('offers the live view only for scheduled or running sessions', () => {
    assert.ok(canWatchLive({ status: 'in_progress' }))
    assert.ok(!canWatchLive({ status: 'draft' }))
  })
})
