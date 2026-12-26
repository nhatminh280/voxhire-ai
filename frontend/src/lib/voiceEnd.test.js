import { test } from 'node:test'
import assert from 'node:assert/strict'
import { farewellDone, statusKey, FAREWELL_QUIET_MS, FAREWELL_CAP_MS, FAREWELL_PRESPEECH_MS } from './voiceEnd.js'

const T0 = 100000
const base = { endedAt: T0, agentPresent: true, quietSince: null, spoken: false }

test('constants', () => {
  assert.equal(FAREWELL_QUIET_MS, 1000)
  assert.equal(FAREWELL_CAP_MS, 15000)
  assert.equal(FAREWELL_PRESPEECH_MS, 5000)
})
test('AI already left: done at once', () => assert.ok(farewellDone({ ...base, now: T0, agentPresent: false, agentState: null })))
test('AI still speaking at 3 s: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 3000, agentState: 'speaking', spoken: true })))
test('spoke, then quiet for 1.2 s: done', () => assert.ok(farewellDone({ ...base, now: T0 + 5200, agentState: 'listening', spoken: true, quietSince: T0 + 4000 })))
test('spoke, then quiet for 0.5 s: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 4500, agentState: 'listening', spoken: true, quietSince: T0 + 4000 })))
test('AI speaking at 15 s: capped', () => assert.ok(farewellDone({ ...base, now: T0 + 15000, agentState: 'speaking', spoken: true })))
test('just under the cap while speaking: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 14999, agentState: 'speaking', spoken: true })))
test('spoke, not speaking but no quietSince yet: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 2000, agentState: 'listening', spoken: true })))
test('spoke, stale quietSince but AI speaks again: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 6000, agentState: 'speaking', spoken: true, quietSince: T0 + 4000 })))
test('end seen while AI is thinking at 1.5 s: not done', () => assert.ok(!farewellDone({ ...base, now: T0 + 1500, agentState: 'thinking' })))
test('AI never speaks: not done at 4.9 s, done at 5 s', () => {
  assert.ok(!farewellDone({ ...base, now: T0 + 4900, agentState: 'listening' }))
  assert.ok(farewellDone({ ...base, now: T0 + 5000, agentState: 'listening' }))
})
test('not spoken yet, quiet-looking state never counts as finished', () => assert.ok(!farewellDone({ ...base, now: T0 + 3000, agentState: 'listening', quietSince: T0 })))

test('status text: listening/thinking become neutral once ended, speaking and joining stay', () => {
  assert.equal(statusKey({ aiState: 'listening', ended: true }), 'ending')
  assert.equal(statusKey({ aiState: 'thinking', ended: true }), 'ending')
  assert.equal(statusKey({ aiState: 'speaking', ended: true }), 'speaking')
  assert.equal(statusKey({ aiState: 'joining', ended: true }), 'joining')
  assert.equal(statusKey({ aiState: 'listening', ended: false }), 'listening')
})
