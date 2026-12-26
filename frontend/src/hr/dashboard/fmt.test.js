import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fmtDays, fmtDelta, fmtNum, fmtPct } from './fmt.js'

test('fmtPct', () => {
  assert.equal(fmtPct(null), '—')
  assert.equal(fmtPct(0), '0%')
  assert.equal(fmtPct(0.5), '50%')
  assert.equal(fmtPct(2 / 3), '67%')
})

test('fmtDelta', () => {
  assert.equal(fmtDelta(5, 2), '+3')
  assert.equal(fmtDelta(1, 3), '−2')
  assert.equal(fmtDelta(2, 2), '±0')
  assert.equal(fmtDelta(1, null), null)
})

test('fmtDays', () => {
  assert.equal(fmtDays(null), '—')
  assert.equal(fmtDays(4), '4.0')
  assert.equal(fmtDays(9.46), '9.5')
  assert.equal(fmtDays(9.46, 'vi'), '9,5') // Vietnamese decimal comma
})

test('fmtNum', () => {
  assert.equal(fmtNum(null), '—')
  assert.equal(fmtNum(40), '40')
  assert.equal(fmtNum(53.3), '53.3')
  assert.equal(fmtNum(53.3, 'vi'), '53,3')
})
