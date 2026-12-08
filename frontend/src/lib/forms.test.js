import { test } from 'node:test'
import assert from 'node:assert/strict'
import { decisionSwitch, isFutureLocalInput, promptCancelled, syncedStructure, templateApplies } from './forms.js'

test('a dirty phase panel keeps the local edits when the server sends a new structure', () => {
  const local = { questions: ['edited'] }
  assert.equal(syncedStructure(local, { questions: ['server'] }, true), local)
})

test('a clean phase panel takes the incoming structure', () => {
  const incoming = { questions: ['server'] }
  assert.equal(syncedStructure({ questions: ['old'] }, incoming, false), incoming)
})

test('only null counts as a cancelled prompt', () => {
  assert.equal(promptCancelled(null), true)
  assert.equal(promptCancelled(''), false)
  assert.equal(promptCancelled('a note'), false)
})

test('the mail template is loaded only while HR has not edited the mail', () => {
  assert.equal(templateApplies(false), true)
  assert.equal(templateApplies(true), false)
})

test('switching the decision over an edited mail needs HR to confirm', () => {
  assert.equal(decisionSwitch(false, false), 'apply')
  assert.equal(decisionSwitch(true, true), 'apply')
  assert.equal(decisionSwitch(true, false), 'keep')
})

test('a reschedule time must be filled in and in the future', () => {
  const now = Date.parse('2026-12-08T03:00:00Z') // 10:00 in Vietnam
  assert.equal(isFutureLocalInput('', now), false)
  assert.equal(isFutureLocalInput('garbage', now), false)
  assert.equal(isFutureLocalInput('2026-12-08T09:59', now), false)
  assert.equal(isFutureLocalInput('2026-12-08T10:00', now), false)
  assert.equal(isFutureLocalInput('2026-12-08T10:01', now), true)
})
