import { test } from 'node:test'
import assert from 'node:assert/strict'
import { interviewerToken, linkHeaders } from './interviewerAuth.js'

test('the token comes from ?t= and is remembered for a reload without it', () => {
  const store = new Map()
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, v),
  }
  assert.equal(interviewerToken('s1', '?t=abc'), 'abc')
  assert.equal(interviewerToken('s1', ''), 'abc')
  assert.equal(interviewerToken('s2', ''), null)
  delete globalThis.sessionStorage
})

test('a link token is sent as X-Interviewer-Token; no token means the HR login', () => {
  assert.deepEqual(linkHeaders('abc'), { 'X-Interviewer-Token': 'abc' })
  assert.equal(linkHeaders(null), null)
})
