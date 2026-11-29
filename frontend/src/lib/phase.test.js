import { test } from 'node:test'
import assert from 'node:assert/strict'
import { actions, editable, notProctored, profileEditable, proctoringOn } from './phase.js'

test('ready can invite and skip', () => assert.deepEqual(actions({ state: 'ready' }), ['save', 'invite', 'skip']))
test('invited with request', () => assert.ok(actions({ state: 'invited', reschedule_request: {} }).includes('answer_request')))
test('done pass schedules next', () => assert.ok(actions({ state: 'done', hr_decision: 'pass' }).includes('schedule_next')))
test('done fail closes case', () => assert.ok(actions({ state: 'done', hr_decision: 'fail' }).includes('close_case')))
test('oa running can extend', () => assert.ok(actions({ state: 'in_progress', type: 'oa' }).includes('extend')))
test('completed case is read only', () => assert.deepEqual(actions({ state: 'ready' }, true), []))
test('editable', () => { assert.ok(editable({ state: 'expired' })); assert.ok(!editable({ state: 'invited' })) })

test('proctoringOn follows the profile the backend sends', () => {
  assert.equal(proctoringOn({ proctoring: 'standard' }), true)
  assert.equal(proctoringOn({ proctoring: 'strict' }), true)
  assert.equal(proctoringOn({ proctoring: 'off' }), false)
  assert.equal(proctoringOn({}), false)
  assert.equal(proctoringOn(null), false)
})
test('profileEditable: Phase 2 only when the backend allows it', () => {
  assert.equal(profileEditable({ type: 'screening', proctoring_allowed: true }), true)
  assert.equal(profileEditable({ type: 'screening', proctoring_allowed: false }), false)
  assert.equal(profileEditable({ type: 'screening' }), false)
  assert.equal(profileEditable({ type: 'interview' }), true)
})
test('notProctored: the pill for a phase the backend does not proctor', () => {
  assert.equal(notProctored({ type: 'screening', proctored: false }), true)
  assert.equal(notProctored({ type: 'screening', proctored: true }), false)
  assert.equal(notProctored({ type: 'screening' }), true)
  assert.equal(notProctored({ type: 'oa' }), false)
})
