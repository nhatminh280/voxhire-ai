import { test } from 'node:test'
import assert from 'node:assert/strict'
import { nextStep } from './nextStep.js'

const s = (order, state, extra = {}) => ({ order, state, hr_decision: null, ...extra })
const c = (sessions, extra = {}) => ({ sessions, current_order: 1, needs_action: [], ...extra })

test('fresh case: set up phase 1', () => {
  assert.deepEqual(nextStep(c([s(1, 'not_set_up'), s(2, 'not_set_up'), s(3, 'not_set_up')])), { text: 'Set up P1', order: 1, go: 'phase', urgent: true })
})

test('ready phase: send invite', () => {
  assert.equal(nextStep(c([s(1, 'ready')])).text, 'Send the P1 invite')
})

test('done without decision beats the current phase', () => {
  const r = nextStep(c([s(1, 'done'), s(2, 'not_set_up')], { current_order: 1 }))
  assert.equal(r.text, 'Review P1 results'); assert.equal(r.order, 1)
})

test('passed phase moves on to the next one', () => {
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'pass' }), s(2, 'not_set_up')], { current_order: 2 })).text, 'Set up P2')
})

test('waiting states are not urgent', () => {
  const r = nextStep(c([s(1, 'evaluating')]))
  assert.equal(r.urgent, false); assert.equal(r.go, null)
})

test('reschedule request and paused AI come first', () => {
  assert.equal(nextStep(c([s(1, 'invited', { reschedule_request: { id: 1 } })])).text, 'P1 reschedule request — answer')
  assert.equal(nextStep(c([s(2, 'in_progress', { voice: { hr_decision: 'no_show' } })], { current_order: 2 })).text, 'P2 AI screening paused — decide')
})

test('all phases passed or skipped: final decision on the report', () => {
  const r = nextStep(c([s(1, 'done', { hr_decision: 'pass' }), s(2, 'skipped'), s(3, 'done', { hr_decision: 'pass' })], { current_order: 3 }))
  assert.deepEqual([r.text, r.go], ['Make the final decision', 'report'])
})

test('hold keeps the phase current', () => {
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'hold' }), s(2, 'not_set_up')])).text, 'Decide on P1')
})

test('fail asks to close the case', () => {
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'fail' })])).text, 'P1 failed — close the case')
})

test('completed case', () => {
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'pass' })], { completed_at: 'x', final_decision: 'hire' })).text, 'Completed · hire')
  assert.equal(nextStep(c([], { completed_at: 'x', needs_action: ['outcome_mail_failed'] })).go, 'report')
})
