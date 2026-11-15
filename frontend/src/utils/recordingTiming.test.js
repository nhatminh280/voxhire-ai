import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  appendRecordingFields,
  appendRecordingTiming,
  markRecordingStarted,
  newRecordingPart,
} from './recordingTiming.js'

describe('recording timing', () => {
  it('sends nothing before the recorder started', () => {
    const fd = new FormData()
    appendRecordingTiming(fd, 'iv-none', 100)
    assert.equal(fd.get('started_at'), null)
  })

  it('sends the first start and the browser clock with every upload', () => {
    markRecordingStarted('iv-1', 1000.5)
    markRecordingStarted('iv-1', 2000) // a later start does not move it
    const fd = new FormData()
    appendRecordingTiming(fd, 'iv-1', 1060)
    assert.equal(fd.get('started_at'), '1000.5')
    assert.equal(fd.get('client_now'), '1060')
  })
})

describe('recording parts', () => {
  it('names every recorder start as its own part', () => {
    const a = newRecordingPart()
    const b = newRecordingPart('audio', 'interviewer', { displayName: 'Binh', identity: 'iv-1' })
    assert.notEqual(a.recordingId, b.recordingId)
    assert.deepEqual([a.kind, a.speaker], ['video', 'candidate'])
    assert.deepEqual([b.kind, b.speaker, b.displayName, b.identity], ['audio', 'interviewer', 'Binh', 'iv-1'])
    assert.ok(Math.abs(a.startedAt - Date.now() / 1000) < 5)
  })

  it('sends the part fields with its own start time', () => {
    const fd = new FormData()
    const part = { recordingId: 'r-1', kind: 'audio', speaker: 'interviewer', startedAt: 500,
      displayName: 'Binh', identity: 'iv-1' }
    appendRecordingFields(fd, 'iv-2', part, 560)
    assert.deepEqual(Object.fromEntries(fd.entries()), {
      recording_id: 'r-1', kind: 'audio', speaker: 'interviewer', display_name: 'Binh',
      identity: 'iv-1', started_at: '500', client_now: '560',
    })
  })

  it('falls back to the single-file timing without a part', () => {
    markRecordingStarted('iv-3', 42)
    const fd = new FormData()
    appendRecordingFields(fd, 'iv-3', undefined, 60)
    assert.deepEqual(Object.fromEntries(fd.entries()), { started_at: '42', client_now: '60' })
  })
})
