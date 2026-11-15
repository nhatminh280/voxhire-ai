import { test } from 'node:test'
import assert from 'node:assert/strict'
import { roomFor } from './candidateRoom.js'

test('an OA session opens the test page', () => {
  assert.equal(roomFor({ session_type: 'oa', session_mode: 'proctored' }), 'oa')
})

test('a human-led session opens the call, whatever its type', () => {
  assert.equal(roomFor({ session_type: 'screening', session_mode: 'human_led' }), 'call')
  assert.equal(roomFor({ session_type: 'technical', session_mode: 'human_led' }), 'call')
})

test('an AI-led session and an old view without a type open the AI room', () => {
  assert.equal(roomFor({ session_type: 'screening', session_mode: 'ai_led' }), 'ai')
  assert.equal(roomFor({}), 'ai')
  assert.equal(roomFor(null), 'ai')
})
