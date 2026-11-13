// F14: the HR checkpoint list merges by checkpoint_id and never loses one.

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  applyCheckpointMessage,
  checkpointCount,
  formatMmSs,
  kindLabel,
  mergeCheckpoints,
  seedCheckpoints,
} from './proctorCheckpoints.js'

function cp(n, over = {}) {
  return {
    checkpoint_id: `iid:tab_switch:${1000 + n}.000`,
    kind: 'tab_switch',
    start_ts: 1000 + n,
    end_ts: 1004 + n,
    start_s: 10 * n,
    end_s: 10 * n + 4,
    n_signals: 2,
    note: `Chuyển tab (2 tín hiệu) #${n}`,
    ...over,
  }
}

const ids = (list) => list.map((c) => c.checkpoint_id)

describe('ui:proctor_checkpoint', () => {
  it('adds the opened checkpoint', () => {
    const list = applyCheckpointMessage([], { type: 'ui:proctor_checkpoint', checkpoint: cp(1) })
    assert.equal(list.length, 1)
    assert.equal(checkpointCount(list), 1)
  })

  it('two checkpoints more than 10 s apart show as two', () => {
    let list = applyCheckpointMessage([], { type: 'ui:proctor_checkpoint', checkpoint: cp(1) })
    list = applyCheckpointMessage(list, { type: 'ui:proctor_checkpoint', checkpoint: cp(2) })
    assert.equal(checkpointCount(list), 2)
  })

  it('a malformed checkpoint leaves the same reference', () => {
    const list = [cp(1)]
    assert.equal(applyCheckpointMessage(list, { type: 'ui:proctor_checkpoint' }), list)
    assert.equal(applyCheckpointMessage(list, { type: 'ui:proctor_checkpoint', checkpoint: { kind: 'x' } }), list)
  })

  it('other message types leave the same reference', () => {
    const list = [cp(1)]
    assert.equal(applyCheckpointMessage(list, { type: 'ui:transcript' }), list)
    assert.equal(applyCheckpointMessage(list, { type: 'ui:proctor_count', count: 4 }), list)
    assert.equal(applyCheckpointMessage(list, null), list)
  })
})

describe('ui:proctor_checkpoints (merge, never drop)', () => {
  it('merges the bundle by id without dropping held checkpoints', () => {
    const held = [cp(1), cp(2)]
    const list = applyCheckpointMessage(held, { type: 'ui:proctor_checkpoints', checkpoints: [cp(2), cp(3)] })
    assert.deepEqual(ids(list), [cp(1), cp(2), cp(3)].map((c) => c.checkpoint_id))
    assert.equal(checkpointCount(list), 3)
  })

  it('an empty bundle drops nothing', () => {
    const held = [cp(1)]
    const list = applyCheckpointMessage(held, { type: 'ui:proctor_checkpoints', checkpoints: [] })
    assert.equal(list, held)
  })

  it('a re-sent id updates in place (one entry), values only grow', () => {
    const grown = cp(1, { end_ts: 1013.9, end_s: 18, n_signals: 5, note: 'Chuyển tab (5 tín hiệu)' })
    let list = mergeCheckpoints([cp(1)], [grown])
    assert.equal(list.length, 1)
    assert.equal(list[0].n_signals, 5)
    assert.equal(list[0].note, 'Chuyển tab (5 tín hiệu)')
    // A late, older copy must not shrink it.
    list = mergeCheckpoints(list, [cp(1)])
    assert.equal(list.length, 1)
    assert.equal(list[0].end_ts, 1013.9)
    assert.equal(list[0].end_s, 18)
    assert.equal(list[0].n_signals, 5)
    assert.equal(list[0].note, 'Chuyển tab (5 tín hiệu)')
  })

  it('keeps the list sorted by start_s', () => {
    const list = mergeCheckpoints([cp(3)], [cp(1), cp(2)])
    assert.deepEqual(list.map((c) => c.start_s), [10, 20, 30])
  })

  it('the same bundle twice keeps the same reference', () => {
    const once = mergeCheckpoints([], [cp(1), cp(2)])
    assert.equal(mergeCheckpoints(once, [cp(2), cp(1)]), once)
  })
})

describe('candidate reload', () => {
  it('2 checkpoints, reload, a new job lists 1: HR still holds 3', () => {
    // HR is in the room the whole time: 2 live checkpoints.
    let list = applyCheckpointMessage([], { type: 'ui:proctor_checkpoint', checkpoint: cp(1) })
    list = applyCheckpointMessage(list, { type: 'ui:proctor_checkpoint', checkpoint: cp(2) })
    assert.equal(checkpointCount(list), 2)
    // The candidate reloads: the new worker job opens one more checkpoint and
    // its count / bundle only know that one.
    list = applyCheckpointMessage(list, { type: 'ui:proctor_checkpoint', checkpoint: cp(3) })
    list = applyCheckpointMessage(list, { type: 'ui:proctor_checkpoints', checkpoints: [cp(3)] })
    assert.equal(checkpointCount(list), 3)
  })

  it('HR reloads: the seed from the backend restores all 3, the room bundle adds none', () => {
    let list = seedCheckpoints([], [cp(1), cp(2), cp(3)])
    list = applyCheckpointMessage(list, { type: 'ui:proctor_checkpoints', checkpoints: [cp(3)] })
    assert.equal(checkpointCount(list), 3)
  })
})

describe('seed from GET', () => {
  it('merges with checkpoints that arrived while the request was in flight', () => {
    const live = [cp(4)]
    const list = seedCheckpoints(live, [cp(1), cp(2)])
    assert.equal(list.length, 3)
    assert.deepEqual(list.map((c) => c.start_s), [10, 20, 40])
  })

  it('a failed or empty seed changes nothing', () => {
    const live = [cp(1)]
    assert.equal(seedCheckpoints(live, []), live)
    assert.equal(seedCheckpoints(live, undefined), live)
    assert.equal(seedCheckpoints(live, { not: 'a list' }), live)
  })
})

describe('display helpers', () => {
  it('formats start_s as mm:ss', () => {
    assert.equal(formatMmSs(754.2), '12:34')
    assert.equal(formatMmSs(0), '00:00')
    assert.equal(formatMmSs(59.9), '00:59')
    assert.equal(formatMmSs(3725), '62:05')
    assert.equal(formatMmSs(-3), '00:00')
    assert.equal(formatMmSs('x'), '00:00')
  })

  it('labels known kinds and passes unknown ones through', () => {
    assert.equal(kindLabel('tab_switch'), 'Chuyển tab')
    assert.equal(kindLabel('new_kind'), 'new_kind')
    assert.equal(kindLabel(undefined), '—')
  })
})
