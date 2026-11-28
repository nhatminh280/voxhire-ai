import { test } from 'node:test'
import assert from 'node:assert/strict'
import { farewellDone, FAREWELL_QUIET_MS, FAREWELL_CAP_MS } from './voiceEnd.js'

const T0 = 100000

test('constants', () => { assert.equal(FAREWELL_QUIET_MS, 1000); assert.equal(FAREWELL_CAP_MS, 15000) })
test('AI already left: done at once', () => assert.ok(farewellDone({ endedAt: T0, now: T0, agentPresent: false, agentState: null, quietSince: null })))
test('AI still speaking at 3 s: not done', () => assert.ok(!farewellDone({ endedAt: T0, now: T0 + 3000, agentPresent: true, agentState: 'speaking', quietSince: null })))
test('AI quiet for 1.2 s: done', () => assert.ok(farewellDone({ endedAt: T0, now: T0 + 5200, agentPresent: true, agentState: 'listening', quietSince: T0 + 4000 })))
test('AI quiet for 0.5 s: not done', () => assert.ok(!farewellDone({ endedAt: T0, now: T0 + 4500, agentPresent: true, agentState: 'listening', quietSince: T0 + 4000 })))
test('AI speaking at 15 s: capped', () => assert.ok(farewellDone({ endedAt: T0, now: T0 + 15000, agentPresent: true, agentState: 'speaking', quietSince: null })))
test('just under the cap while speaking: not done', () => assert.ok(!farewellDone({ endedAt: T0, now: T0 + 14999, agentPresent: true, agentState: 'speaking', quietSince: null })))
test('not speaking but no quietSince yet: not done', () => assert.ok(!farewellDone({ endedAt: T0, now: T0 + 2000, agentPresent: true, agentState: 'listening', quietSince: null })))
test('quietSince stale but AI speaks again: not done', () => assert.ok(!farewellDone({ endedAt: T0, now: T0 + 6000, agentPresent: true, agentState: 'speaking', quietSince: T0 + 4000 })))
