import { test } from 'node:test'
import assert from 'node:assert/strict'
import { claims, isOver, pickToken } from './entryCode.js'

const jwt = (c) => `h.${Buffer.from(JSON.stringify(c)).toString('base64url')}.s`
const NOW = 1000
const link = jwt({ sub: 's1', v: 2, exp: 9000 })

test('claims reads a base64url payload and survives junk', () => {
  assert.equal(claims(jwt({ name: '~~~???>>>' })).name, '~~~???>>>')
  for (const x of ['', 'abc', 'a.%%.c']) assert.equal(claims(x), null)
})

test('pickToken keeps this browser\'s token for the same link only', () => {
  const dev = jwt({ sub: 's1', v: 2, d: 'x', exp: 9000 })
  assert.equal(pickToken(link, dev, NOW), dev)
  assert.equal(pickToken(null, dev, NOW), dev) // the page reopened without ?t=
  assert.equal(pickToken(link, null, NOW), link)
  assert.equal(pickToken(link, 'junk', NOW), link)
  assert.equal(pickToken(link, jwt({ sub: 's1', v: 1, d: 'x', exp: 9000 }), NOW), link) // moved to another time
  assert.equal(pickToken(link, jwt({ sub: 's2', v: 2, d: 'x', exp: 9000 }), NOW), link)
  assert.equal(pickToken(link, jwt({ sub: 's1', v: 2, d: 'x', exp: 999 }), NOW), link) // ended
})

test('isOver: a replaced device has not finished the phase', () => {
  assert.equal(isOver({ status: 409, detail: 'phase_done' }), true)
  assert.equal(isOver({ status: 409, detail: 'device_replaced' }), false)
  assert.equal(isOver({ status: 403, detail: 'verify_required' }), false)
})
