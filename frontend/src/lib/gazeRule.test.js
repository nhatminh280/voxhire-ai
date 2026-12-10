// The look-away rule of the browser check, run on scripted frames (same cases as
// ai-services/evaluation/proctor_video/tests/test_browser_eye.py): eyes-only vs head_turned vs no_face, the reason
// decided over the whole episode, a short return that keeps the episode open.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { gazeEndDetails, gazeStep, newGazeState } from './gazeRule.js'

const CFG = { base: { yaw: 0, pitch: 0 }, eyeBase: [0, 0], yawLimit: 12, pitchLimit: 22, gazeMs: 4000 }
const CENTER = { n: 1, pose: { yaw: 0, pitch: 0 }, eyes: [0, 0] }
const EYES = { n: 1, pose: { yaw: 0, pitch: 0 }, eyes: [0.6, 0] } // head in range, eyes off (|0.6 - 0| > 0.25)
const HEAD = { n: 1, pose: { yaw: 30, pitch: 0 }, eyes: [0, 0] }
const NOFACE = { n: 0, pose: null, eyes: null }

// Feed frames at 4 fps; every call is (frame, seconds). Returns the starts and ends in order, tracking the open state.
function run(script, cfg = CFG) {
  const state = newGazeState()
  const log = []
  let open = false
  for (const [frame, from, to] of script) {
    for (let t = from; t <= to + 1e-9; t += 0.25) {
      const r = gazeStep(state, { ...frame, now: t * 1000, open }, cfg)
      if (r.start) { open = true; log.push(['start', r.start.at, r.start.reason]) }
      if (r.end) { open = false; log.push(['end', r.end.at, r.end.details]) }
    }
  }
  return { log, state }
}

test('eyes off for the whole gaze time opens an eyes-only mark and ends with no change', () => {
  const { log } = run([[CENTER, 0, 1], [EYES, 1.25, 7], [CENTER, 7.25, 9]])
  assert.deepEqual(log.map((x) => x.slice(0, 3)), [['start', 1250, 'eyes'], ['end', 7250, undefined]])
})

test('eyes off for less than the gaze time opens nothing', () => {
  assert.deepEqual(run([[EYES, 0, 3.5], [CENTER, 3.75, 6]]).log, [])
})

test('a head turn in the run before the mark opens makes it head_turned from the start', () => {
  const { log } = run([[EYES, 0, 2], [HEAD, 2.25, 2.5], [EYES, 2.75, 5], [CENTER, 5.25, 7]])
  assert.deepEqual(log[0], ['start', 0, 'head_turned'])
  assert.equal(log[1][2], undefined) // already head_turned: nothing to upgrade
})

test('eyes first, head later in the same episode: the end carries head_turned', () => {
  const { log } = run([[EYES, 0, 4.5], [HEAD, 4.75, 8], [CENTER, 8.25, 10]])
  assert.deepEqual(log[0], ['start', 0, 'eyes'])
  assert.deepEqual(log[1], ['end', 8250, { reason: 'head_turned' }])
})

test('a short return (under 1 s) inside an open episode keeps it, and the head frame after it still counts', () => {
  const { log } = run([[EYES, 0, 4.5], [CENTER, 4.75, 5.25], [HEAD, 5.5, 7], [CENTER, 7.25, 9]])
  assert.equal(log.filter((x) => x[0] === 'start').length, 1)
  assert.deepEqual(log.at(-1), ['end', 7250, { reason: 'head_turned' }])
})

test('the face absent for a continuous gazeMs later in an eyes-only episode ends as no_face', () => {
  const { log } = run([[EYES, 0, 4.5], [NOFACE, 4.75, 8.75], [CENTER, 9, 11]])
  assert.deepEqual(log.at(-1), ['end', 9000, { reason: 'no_face' }])
  const short = run([[EYES, 0, 4.5], [NOFACE, 4.75, 8.5], [CENTER, 8.75, 11]]) // 3.75 s: not yet a real absence
  assert.deepEqual(short.log.at(-1)[2], { reason: 'head_turned' })
})

test('a short face loss (0.5 s, a tracking blip) inside an eyes-only episode ends as head_turned, not no_face', () => {
  const { log } = run([[EYES, 0, 4.5], [NOFACE, 4.75, 5.25], [EYES, 5.5, 6], [CENTER, 6.25, 8]])
  assert.deepEqual(log.at(-1), ['end', 6250, { reason: 'head_turned' }])
})

test('two short face losses that add up to more than gazeMs are still blips', () => {
  const { log } = run([[EYES, 0, 4.5], [NOFACE, 4.75, 6.25], [EYES, 6.5, 7], [NOFACE, 7.25, 8.75], [EYES, 9, 9.5], [CENTER, 9.75, 11]])
  assert.deepEqual(log.at(-1)[2], { reason: 'head_turned' })
})

test('no face for the gaze time opens as no_face; a head turn opens as head_turned', () => {
  assert.deepEqual(run([[NOFACE, 0, 4.5]]).log, [['start', 0, 'no_face']])
  assert.deepEqual(run([[HEAD, 0, 4.5]]).log, [['start', 0, 'head_turned']])
})

test('a new run after the mark closed forgets the old head turn', () => {
  const { log } = run([[HEAD, 0, 4.5], [CENTER, 4.75, 7], [EYES, 7.25, 12], [CENTER, 12.25, 14]])
  const starts = log.filter((x) => x[0] === 'start').map((x) => x[2])
  assert.deepEqual(starts, ['head_turned', 'eyes'])
  assert.equal(log.at(-1)[2], undefined)
})

test('the strict gaze time (3 s) opens sooner', () => {
  const { log } = run([[EYES, 0, 3.25]], { ...CFG, gazeMs: 3000 })
  assert.deepEqual(log, [['start', 0, 'eyes']])
})

test('thresholds are strict: exactly at the yaw limit is not away; the eye limit follows eyesAway', () => {
  assert.deepEqual(run([[{ n: 1, pose: { yaw: 12, pitch: 22 }, eyes: [0.25, 0] }, 0, 6]]).log, [])
  assert.equal(run([[{ n: 1, pose: { yaw: 12.1, pitch: 0 }, eyes: [0, 0] }, 0, 4]]).log[0][2], 'head_turned')
})

test('gazeEndDetails: only an eyes-only mark with a later head turn or no-face upgrades', () => {
  assert.equal(gazeEndDetails({ openReason: 'eyes', runHead: false, runNoFace: false }), undefined)
  assert.deepEqual(gazeEndDetails({ openReason: 'eyes', runHead: true, runNoFace: false }), { reason: 'head_turned' })
  assert.deepEqual(gazeEndDetails({ openReason: 'eyes', runHead: true, runNoFace: true }), { reason: 'no_face' })
  assert.equal(gazeEndDetails({ openReason: 'head_turned', runHead: true, runNoFace: false }), undefined)
  assert.equal(gazeEndDetails({ openReason: null, runHead: true, runNoFace: false }), undefined)
})
