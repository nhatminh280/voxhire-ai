import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  TICKET_CATEGORIES,
  categoryLabel,
  isBlocking,
  ticketDiagnostics,
  ticketText,
} from './tickets.js'

describe('tickets', () => {
  it('labels every category in both languages', () => {
    for (const c of TICKET_CATEGORIES) {
      assert.notEqual(categoryLabel(c, 'vi'), c)
      assert.notEqual(categoryLabel(c, 'en'), c)
    }
    assert.equal(ticketText('vi-VN').button, 'Báo lỗi')
    assert.equal(ticketText('en').button, 'Report a problem')
  })

  it('knows which problems stop the candidate answering', () => {
    assert.deepEqual(TICKET_CATEGORIES.filter(isBlocking), ['audio', 'video', 'editor'])
  })

  it('attaches only device and call state', () => {
    const d = ticketDiagnostics({ userAgent: 'x'.repeat(400), livekitStatus: 'connected',
      reconnects: 2, mode: 'code', micMuted: false, online: true, cv: 'secret' })
    assert.deepEqual(Object.keys(d).sort(), ['browser', 'connection', 'mic_muted', 'online', 'reconnects', 'screen'])
    assert.equal(d.browser.length, 300)
    assert.deepEqual(ticketDiagnostics(), {})
  })
})
