import { test } from 'node:test'
import assert from 'node:assert/strict'
import { actions, editable } from './phase.js'

test('ready can invite and skip', () => assert.deepEqual(actions({ state: 'ready' }), ['save', 'invite', 'skip']))
test('invited with request', () => assert.ok(actions({ state: 'invited', reschedule_request: {} }).includes('answer_request')))
test('done pass schedules next', () => assert.ok(actions({ state: 'done', hr_decision: 'pass' }).includes('schedule_next')))
test('done fail closes case', () => assert.ok(actions({ state: 'done', hr_decision: 'fail' }).includes('close_case')))
test('oa running can extend', () => assert.ok(actions({ state: 'in_progress', type: 'oa' }).includes('extend')))
test('completed case is read only', () => assert.deepEqual(actions({ state: 'ready' }, true), []))
test('editable', () => { assert.ok(editable({ state: 'expired' })); assert.ok(!editable({ state: 'invited' })) })
