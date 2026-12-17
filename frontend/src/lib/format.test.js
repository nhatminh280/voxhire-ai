import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fmtDate } from './format.js'

test('fmtDate shows the day in Vietnam time', () => {
  assert.equal(fmtDate(null), '—')
  assert.equal(fmtDate('2026-12-09T20:00:00Z', 'vi'), '10/12/2026') // 03:00 on the 10th in Asia/Ho_Chi_Minh
  assert.equal(fmtDate('2026-12-09T20:00:00Z', 'en'), '10 Dec 2026') // en-GB, as the rest of the UI
})
