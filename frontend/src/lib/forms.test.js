import { test } from 'node:test'
import assert from 'node:assert/strict'
import { promptCancelled, syncedStructure, templateApplies } from './forms.js'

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
