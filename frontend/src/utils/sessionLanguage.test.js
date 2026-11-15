import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import { roomText, sessionLang } from './sessionLanguage.js'

describe('sessionLang', () => {
  it('maps any Vietnamese tag to vi and everything else to en', () => {
    assert.equal(sessionLang('vi'), 'vi')
    assert.equal(sessionLang('vi-VN'), 'vi')
    assert.equal(sessionLang(' VI '), 'vi')
    assert.equal(sessionLang('en'), 'en')
    assert.equal(sessionLang('fr'), 'en')
    assert.equal(sessionLang(undefined), 'en')
  })
})

describe('roomText', () => {
  it('gives the candidate strings in the session language only', () => {
    assert.equal(roomText('vi').warnings, 'Cảnh báo')
    assert.equal(roomText('en').warnings, 'Warnings')
    assert.match(roomText('vi').warningsHint, /vẫn tiếp tục/)
    assert.match(roomText('en').warningsHint, /continues normally/)
    assert.equal(roomText('vi').kinds.qa, 'Hỏi đáp')
  })
})
