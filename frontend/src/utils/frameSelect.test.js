import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  EVIDENCE_OFFSETS_MS,
  evidenceEnd,
  hasFramesUntil,
  selectFrames,
} from './frameSelect.js'

// A buffer at ~2 fps (every 500 ms) with a little jitter.
const buffer = (from, to, step = 500, jitter = 30) => {
  const frames = []
  for (let t = from, i = 0; t <= to; t += step, i += 1) {
    frames.push({ t: t + (i % 2 ? jitter : -jitter), blob: `f${i}` })
  }
  return frames
}

describe('evidence frames', () => {
  it('picks 7 frames at 1 s spacing around the start, nearest first', () => {
    const start = 100_000
    const picks = selectFrames(buffer(start - 6000, start + 4000), start)
    assert.equal(picks.length, 7)
    picks.forEach((p, i) => {
      assert.ok(Math.abs(p.offsetMs - EVIDENCE_OFFSETS_MS[i]) <= 30, `${p.offsetMs}`)
      assert.equal(p.offsetMs, Math.round(p.frame.t - start))
    })
  })

  it('skips a target with no frame near it and never uses a frame twice', () => {
    const start = 50_000
    // the capture stalled from -1.5 s to +0.6 s
    const frames = buffer(start - 4000, start + 3500, 500, 0).filter(
      (f) => f.t - start < -1500 || f.t - start > 600,
    )
    const picks = selectFrames(frames, start)
    assert.deepEqual(picks.map((p) => p.offsetMs), [-3000, -2000, 1000, 2000, 3000])
    assert.equal(new Set(picks.map((p) => p.frame)).size, picks.length)
    // two targets nearest to one frame: the frame goes to the first
    const lone = [{ t: start + 400, blob: 'x' }]
    assert.deepEqual(selectFrames(lone, start).map((p) => p.offsetMs), [400])
    assert.deepEqual(selectFrames([], start), [])
    assert.deepEqual(selectFrames(undefined, start), [])
  })

  it('waits until the +3 s frame exists', () => {
    const start = 10_000
    assert.equal(evidenceEnd(start), 13_000)
    assert.equal(hasFramesUntil(buffer(start - 3000, start + 2500, 500, 0), evidenceEnd(start)), false)
    assert.equal(hasFramesUntil(buffer(start - 3000, start + 3000, 500, 0), evidenceEnd(start)), true)
  })
})
