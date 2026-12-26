import { test } from 'node:test'
import assert from 'node:assert/strict'
import { normEmail, normPhone } from './normalize.js'

test('email', () => { assert.equal(normEmail(' An.Tran@Gmail.com '), 'an.tran@gmail.com'); assert.equal(normEmail(' '), null) })
test('phone', () => {
  assert.equal(normPhone('+84 912-345-678'), '0912345678')
  assert.equal(normPhone('84912345678'), '0912345678')
  assert.equal(normPhone('0912 345 678'), '0912345678')
  assert.equal(normPhone('123'), null)
})
