import { test } from 'node:test'
import assert from 'node:assert/strict'
import { nextStep, stepText } from './nextStep.js'
import { translate } from '../lib/i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'

const s = (order, state, extra = {}) => ({ order, state, hr_decision: null, ...extra })
const c = (sessions, extra = {}) => ({ sessions, current_order: 1, needs_action: [], ...extra })
const t = (k, v) => translate({ en }, 'en', k, v)
const text = (cs) => stepText(nextStep(cs), t, () => 'Sat 12 Dec, 12:32')

test('fresh case: set up phase 1', () => {
  const r = nextStep(c([s(1, 'not_set_up'), s(2, 'not_set_up'), s(3, 'not_set_up')]))
  assert.deepEqual([r.key, r.order, r.go, r.urgent], ['setUp', 1, 'phase', true])
  assert.equal(stepText(r, t), 'Set up P1')
})

test('ready phase: send invite', () => {
  assert.equal(text(c([s(1, 'ready')])), 'Send the P1 invite')
})

test('done without decision beats the current phase', () => {
  const r = nextStep(c([s(1, 'done'), s(2, 'not_set_up')], { current_order: 1 }))
  assert.deepEqual([r.key, r.order], ['review', 1])
})

test('passed phase moves on to the next one', () => {
  assert.equal(text(c([s(1, 'done', { hr_decision: 'pass' }), s(2, 'not_set_up')], { current_order: 2 })), 'Set up P2')
})

test('waiting states are not urgent; invited shows the time', () => {
  const r = nextStep(c([s(1, 'evaluating')]))
  assert.equal(r.urgent, false); assert.equal(r.go, null)
  assert.equal(text(c([s(1, 'invited', { scheduled_at: '2026-12-12T05:32:00Z' })])), 'P1 · Sat 12 Dec, 12:32')
})

test('reschedule request and paused AI come first', () => {
  assert.equal(nextStep(c([s(1, 'invited', { reschedule_request: { id: 1 } })])).key, 'reschedule')
  assert.equal(nextStep(c([s(2, 'in_progress', { voice: { hr_decision: 'no_show' } })], { current_order: 2 })).key, 'paused')
})

test('all phases passed or skipped: final decision on the report', () => {
  const r = nextStep(c([s(1, 'done', { hr_decision: 'pass' }), s(2, 'skipped'), s(3, 'done', { hr_decision: 'pass' })], { current_order: 3 }))
  assert.deepEqual([r.key, r.go], ['final', 'report'])
})

test('hold keeps the phase current; fail asks to close the case', () => {
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'hold' }), s(2, 'not_set_up')])).key, 'decide')
  assert.equal(nextStep(c([s(1, 'done', { hr_decision: 'fail' })])).key, 'failed')
})

test('completed case', () => {
  assert.equal(text(c([s(1, 'done', { hr_decision: 'pass' })], { completed_at: 'x', final_decision: 'hire' })), 'Completed · Hire')
  assert.equal(nextStep(c([], { completed_at: 'x', needs_action: ['outcome_mail_failed'] })).go, 'report')
})

test('every step key has en and vi text', () => {
  for (const k of ['mailFailed', 'completed', 'paused', 'reschedule', 'review', 'expired', 'failed', 'final', 'setUp', 'send', 'invited', 'waiting', 'live', 'evaluating', 'decide', 'none']) {
    assert.equal(typeof en.hr.next[k], 'string', `en hr.next.${k}`)
    assert.equal(typeof vi.hr.next[k], 'string', `vi hr.next.${k}`)
  }
})
