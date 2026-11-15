import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  ANSWER_DONE,
  applySessionEvent,
  dismissShownText,
  formatClock,
  initialSessionFlow,
  isAiLed,
  joinConflict,
  testSecondsLeft,
} from './sessionFlow.js'

describe('session flow', () => {
  it('pauses and resumes', () => {
    let s = applySessionEvent(initialSessionFlow(), { type: 'ui:paused', reason: 'connection' })
    assert.deepEqual([s.paused, s.pauseReason], [true, 'connection'])
    s = applySessionEvent(s, { type: 'ui:resumed' })
    assert.deepEqual([s.paused, s.pauseReason], [false, null])
  })

  it('shows a line as text until dismissed; blank text is ignored', () => {
    let s = applySessionEvent(initialSessionFlow(), { type: 'ui:show_text', text: '  Câu hỏi 1?  ' })
    assert.equal(s.shownText, 'Câu hỏi 1?')
    assert.equal(applySessionEvent(s, { type: 'ui:show_text', text: ' ' }).shownText, 'Câu hỏi 1?')
    assert.equal(dismissShownText(s).shownText, null)
  })

  it('counts an OA phase down by the server clock', () => {
    const msg = { type: 'ui:phase', phase_id: 'test', kind: 'quiz', deadline: 1600, server_now: 1000 }
    const s = applySessionEvent(initialSessionFlow(), msg, 2_000_000) // client clock far off
    assert.equal(s.test.kind, 'quiz')
    assert.equal(testSecondsLeft(s.test, 2_000_000), 600)
    assert.equal(testSecondsLeft(s.test, 2_000_000 + 700_000), 0) // never negative
    assert.equal(testSecondsLeft({ deadline: null }), null)
    assert.equal(formatClock(600), '10:00')
    assert.equal(formatClock(65), '1:05')
  })

  it('knows an AI-led session and the Done message', () => {
    assert.equal(isAiLed({ session_mode: 'ai_led' }), true)
    assert.equal(isAiLed({ session_mode: 'proctored' }), false)
    assert.deepEqual(ANSWER_DONE, { type: 'candidate:answer_done' })
  })

  it('tells audio still being prepared from a session open elsewhere', () => {
    assert.equal(joinConflict({ code: 'audio_pending' }), 'preparing')
    assert.equal(joinConflict({ code: 'session_active' }), 'locked')
    assert.equal(joinConflict('x'), 'locked')
  })

  it('ignores other messages', () => {
    const s = initialSessionFlow()
    assert.equal(applySessionEvent(s, { type: 'ui:progress' }), s)
    assert.equal(applySessionEvent(s, null), s)
  })
})
