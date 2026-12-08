import { test } from 'node:test'
import assert from 'node:assert/strict'
import { actions, editable, mailStatusKey, MAIL_STATUSES, NOTIFY_KINDS, notProctored, PHASES, profileEditable, proctoringOn, STATES } from './phase.js'
import { hasKey } from './i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'

const DICTS = { en, vi }
const covers = (prefix, codes) => {
  const missing = []
  for (const lang of ['en', 'vi']) for (const c of codes) if (!hasKey(DICTS, lang, `${prefix}.${c}`)) missing.push(`${lang}:${prefix}.${c}`)
  assert.deepEqual(missing, [])
}
test('every state has state.<code> in en and vi', () => covers('state', STATES))
test('every phase has phase.<code> in en and vi', () => covers('phase', PHASES))
test('every orchestrator notice kind has notify.<kind> in en and vi', () => covers('notify', NOTIFY_KINDS))
test('every mail status has mail.<code> in en and vi', () => covers('mail', MAIL_STATUSES))
test('mailStatusKey folds the backend strings', () => {
  assert.equal(mailStatusKey('sent'), 'sent')
  assert.equal(mailStatusKey('sending'), 'sending')
  assert.equal(mailStatusKey('failed: SMTP down'), 'failed')
  assert.equal(mailStatusKey('skipped: open link'), 'skipped')
  assert.equal(mailStatusKey('not sent (HR informed the candidate otherwise)'), 'not_sent')
  assert.equal(mailStatusKey(null), 'unknown')
})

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
