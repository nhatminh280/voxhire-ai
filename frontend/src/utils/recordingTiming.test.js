import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { appendRecordingTiming, markRecordingStarted } from './recordingTiming.js'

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
