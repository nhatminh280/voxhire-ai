import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  AUTOSAVE_DEBOUNCE_MS,
  AUTOSAVE_MAX_WAIT_MS,
  clockOffset,
  emptyQueue,
  flushDue,
  formatCountdown,
  hasPending,
  isCodeTouched,
  isDesktopViewport,
  navigatorEntries,
  neighbour,
  optionLetter,
  progressOf,
  queueAnswer,
  queueCode,
  requeue,
  screenFor,
  secondsLeft,
  submitWarning,
  takeBatch,
  timeTone,
  withPending,
} from './oaTest.js'

const ITEMS = {
  quiz: [{ id: 'q1', question: 'A?' }, { id: 'q2', question: 'B?' }],
  tasks: [{ id: 't1', title: 'Two Sum', starter_code: 'def two_sum(nums, target):\n    pass\n' }],
}

describe('OA countdown', () => {
  it('counts down on the server clock even when the client clock is off', () => {
    const offset = clockOffset(1000, 2_000_000) // the client is 1000 s ahead
    assert.equal(offset, -1000)
    assert.equal(secondsLeft(1600, offset, 2_000_000), 600)
    assert.equal(secondsLeft(1600, offset, 2_000_000 + 599_500), 1) // never shows 0 early
    assert.equal(secondsLeft(1600, offset, 2_000_000 + 700_000), 0) // never negative
    assert.equal(secondsLeft(null, offset), null)
    assert.equal(clockOffset(undefined, 5000), 0)
  })

  it('formats and colours the time left', () => {
    assert.equal(formatCountdown(45 * 60), '45:00')
    assert.equal(formatCountdown(65), '01:05')
    assert.equal(formatCountdown(3725), '1:02:05')
    assert.equal(formatCountdown(null), '--:--')
    assert.deepEqual([timeTone(900), timeTone(300), timeTone(60), timeTone(null)],
      ['normal', 'low', 'critical', 'normal'])
  })
})

describe('OA screens', () => {
  it('opens the lobby, the resume gate, the thank-you screen or a closed screen', () => {
    assert.equal(screenFor({ state: 'not_started', status: 'scheduled' }), 'lobby')
    assert.equal(screenFor({ state: 'running', status: 'in_progress' }), 'resume')
    assert.equal(screenFor({ state: 'submitted', status: 'evaluating' }), 'submitted')
    assert.equal(screenFor({ state: 'running', status: 'canceled' }), 'closed')
    assert.equal(screenFor({ state: 'not_started', status: 'completed' }), 'closed')
    assert.equal(screenFor(null), 'closed')
  })

  it('keeps phones and small windows out', () => {
    assert.equal(isDesktopViewport(1440, false), true)
    assert.equal(isDesktopViewport(800, false), false)
    assert.equal(isDesktopViewport(1440, true), false)
  })
})

describe('OA navigator', () => {
  it('lists quiz questions then coding tasks, marked when done', () => {
    const code = { t1: 'def two_sum(nums, target):\n    return [0, 1]\n' }
    const entries = navigatorEntries(ITEMS, { q2: 0 }, code)
    assert.deepEqual(entries.map((e) => [e.label, e.done]), [['Q1', false], ['Q2', true], ['T1', true]])
    assert.deepEqual(progressOf(entries), { quiz: { done: 1, total: 2 }, tasks: { done: 1, total: 1 } })
  })

  it('does not count untouched starter code as done', () => {
    const starter = ITEMS.tasks[0].starter_code
    assert.equal(isCodeTouched(starter, starter), false)
    assert.equal(isCodeTouched(`${starter}\n`, starter), false)
    assert.equal(isCodeTouched('', starter), false)
    assert.equal(isCodeTouched(undefined, starter), false)
    assert.equal(isCodeTouched('x = 1', starter), true)
  })

  it('moves to the previous and next entry', () => {
    const entries = navigatorEntries(ITEMS)
    assert.equal(neighbour(entries, 'quiz:q1', 1), 'quiz:q2')
    assert.equal(neighbour(entries, 'quiz:q2', 1), 'task:t1')
    assert.equal(neighbour(entries, 'quiz:q1', -1), null)
    assert.equal(neighbour(entries, 'task:t1', 1), null)
    assert.equal(neighbour(entries, 'missing', 1), 'quiz:q1')
    assert.deepEqual([0, 1, 2, 3].map(optionLetter), ['A', 'B', 'C', 'D'])
  })

  it('warns about unfinished work before the submit', () => {
    assert.equal(submitWarning({ quiz: { done: 1, total: 2 }, tasks: { done: 0, total: 2 } }),
      'You still have 1 unanswered question and 2 coding tasks without code.')
    assert.equal(submitWarning({ quiz: { done: 2, total: 2 }, tasks: { done: 1, total: 1 } }), null)
  })
})

describe('OA autosave queue', () => {
  it('waits for a pause in editing, but not forever', () => {
    let q = emptyQueue()
    assert.equal(hasPending(q), false)
    assert.equal(flushDue(q, 0), false)
    q = queueAnswer(q, 'q1', 2, 1000)
    assert.equal(flushDue(q, 1000 + AUTOSAVE_DEBOUNCE_MS - 1), false)
    assert.equal(flushDue(q, 1000 + AUTOSAVE_DEBOUNCE_MS), true)
    // typing every half second still saves after MAX_WAIT
    for (let t = 1500; t < 1000 + AUTOSAVE_MAX_WAIT_MS; t += 500) q = queueCode(q, 't1', `v${t}`, t)
    assert.equal(flushDue(q, q.lastAt + 1), false)
    assert.equal(flushDue(q, 1000 + AUTOSAVE_MAX_WAIT_MS), true)
  })

  it('sends one batch and puts a failed one back under newer edits', () => {
    let q = queueCode(queueAnswer(emptyQueue(), 'q1', 2, 10), 't1', 'old', 20)
    const { batch, queue } = takeBatch(q)
    assert.deepEqual(batch, { answers: { q1: 2 }, code: { t1: 'old' } })
    assert.equal(hasPending(queue), false)
    q = queueCode(queue, 't1', 'new', 30) // edited while the batch was in flight
    q = requeue(q, batch, 40)
    assert.deepEqual([q.answers, q.code], [{ q1: 2 }, { t1: 'new' }])
    assert.equal(requeue(emptyQueue(), { answers: {}, code: {} }).firstAt, null)
  })

  it('shows unsaved edits on top of the saved state', () => {
    assert.deepEqual(withPending({ q1: 0, q2: 1 }, { q2: 3 }), { q1: 0, q2: 3 })
    assert.deepEqual(withPending(null, undefined), {})
  })
})
