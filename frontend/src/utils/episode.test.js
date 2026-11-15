import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { createEpisode } from './episode.js'

function track(opts) {
  const calls = []
  const ep = createEpisode({
    ...opts,
    onStart: (startedTs) => calls.push(['start', startedTs]),
    onEnd: (endedTs, startedTs) => calls.push(['end', endedTs, startedTs]),
  })
  // samples: [[t, present], ...]
  const run = (samples) => samples.forEach(([t, present]) => ep.update(present, t))
  return { ep, calls, run }
}

describe('detector episodes', () => {
  it('reports one event from when the condition started, ended at the last sample', () => {
    const { calls, run } = track({ thresholdMs: 5000 })
    run([[0, false], [1000, true], [3000, true], [6000, true], [9000, true], [9250, false]])
    assert.deepEqual(calls, [['start', 1000], ['end', 9000, 1000]])
  })

  it('a short condition is never reported; a return resets the threshold', () => {
    const { calls, run } = track({ thresholdMs: 5000 })
    run([[0, true], [4000, true], [4250, false], [5000, true], [9000, true], [9250, false]])
    assert.deepEqual(calls, [])
  })

  it('bridges detector flicker before and after the event starts', () => {
    const { calls, run } = track({ thresholdMs: 2500, startGraceMs: 700, endGraceMs: 700 })
    run([
      [0, true], [400, false], [800, true], // a dropped frame: still one episode
      [2600, true], // reported from 0
      [3000, false], [3400, true], // flicker after the start: not a new event
      [3800, false], [4200, false], [4300, false], // gone > 700 ms after 3400
      [5000, true], [8000, true], // a new episode
    ])
    assert.deepEqual(calls, [['start', 0], ['end', 3400, 0], ['start', 5000]])
  })

  it('closes an open event when monitoring stops', () => {
    const { ep, calls, run } = track({ thresholdMs: 0 })
    run([[100, true]])
    assert.equal(ep.isOpen(), true)
    ep.close(500)
    ep.close(600)
    assert.deepEqual(calls, [['start', 100], ['end', 500, 100]])
    assert.equal(ep.isOpen(), false)
  })
})
