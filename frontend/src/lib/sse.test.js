import { test } from 'node:test'
import assert from 'node:assert/strict'
import { reconnectDelay } from './sse.js'

test('reconnect delay doubles from one second', () => {
  assert.equal(reconnectDelay(0), 1000)
  assert.equal(reconnectDelay(1), 2000)
  assert.equal(reconnectDelay(3), 8000)
})

test('reconnect delay is capped at 30 seconds', () => {
  assert.equal(reconnectDelay(10), 30000)
  assert.equal(reconnectDelay(1000), 30000)
})
