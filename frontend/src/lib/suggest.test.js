import { test } from 'node:test'
import assert from 'node:assert/strict'
import { appendSuggested, applySuggestion, changeTag, existingTexts } from './suggest.js'

const OLD = [
  { id: 'q1', text: 'Tell me about yourself', tag: 'behavioral', must_ask: true },
  { id: 'q2', text: '  What is a mutex?  ', tag: 'qa', must_ask: true },
]
const NEW = [
  { text: 'Explain a race condition', tag: 'qa', expected: 'shared state', competency: 'concurrency', must_ask: false, followup: 'auto', est_minutes: 3 },
  { text: 'A time you disagreed with a lead', tag: 'behavioral', expected: 'STAR', must_ask: false, followup: 'auto', est_minutes: 3 },
]

test('appends at the end and leaves existing questions untouched', () => {
  const out = appendSuggested(OLD, NEW)
  assert.equal(out.length, 4)
  assert.deepEqual(out.slice(0, 2), OLD)
  assert.deepEqual(out.slice(2).map((q) => q.text), NEW.map((q) => q.text))
  assert.equal(OLD.length, 2)
})

test('ids are unique even in the same millisecond and against existing ids', () => {
  const out = appendSuggested(OLD, NEW, () => 'q1')
  const ids = out.map((q) => q.id)
  assert.equal(new Set(ids).size, ids.length)
  assert.equal(out.every((q) => q.id), true)
  const real = appendSuggested(OLD, [...NEW, ...NEW, ...NEW]).map((q) => q.id)
  assert.equal(new Set(real).size, real.length)
})

test('keeps every field the server returned, including competency', () => {
  const [a] = appendSuggested([], NEW)
  assert.equal(a.competency, 'concurrency')
  assert.equal(a.expected, 'shared state')
  assert.equal(a.must_ask, false)
  assert.equal(a.followup, 'auto')
  assert.equal(a.est_minutes, 3)
  assert.equal(a.tag, 'qa')
})

test('existing texts: trimmed, blanks dropped, unsaved ones included', () => {
  assert.deepEqual(existingTexts([...OLD, { id: 'q3', text: '   ' }, { id: 'q4', text: '' }, { id: 'q5', text: 'Unsaved draft' }]),
    ['Tell me about yourself', 'What is a mutex?', 'Unsaved draft'])
  assert.deepEqual(existingTexts([]), [])
  assert.deepEqual(existingTexts(undefined), [])
})

test('empty reply changes nothing', () => {
  assert.deepEqual(appendSuggested(OLD, []), OLD)
  assert.deepEqual(appendSuggested(OLD, undefined), OLD)
  assert.deepEqual(appendSuggested([], []), [])
})

test('applySuggestion: edits made during the wait are kept, new questions go after them', () => {
  const now = { name: 'x', screening: { followups_max: 5, questions: [{ id: 'q1', text: 'edited while waiting' }, { id: 'q9', text: 'typed meanwhile' }] } }
  const { structure, openIndex } = applySuggestion(now, NEW)
  assert.equal(structure.screening.followups_max, 5)
  assert.equal(structure.name, 'x')
  assert.deepEqual(structure.screening.questions.slice(0, 2), now.screening.questions)
  assert.equal(structure.screening.questions.length, 4)
  assert.equal(openIndex, 2)
  assert.equal(now.screening.questions.length, 2)
})

test('applySuggestion: deleting a question during the wait moves the open index', () => {
  const now = { screening: { questions: [{ id: 'q2', text: 'only one left' }] } }
  assert.equal(applySuggestion(now, NEW).openIndex, 1)
})

test('applySuggestion: no screening yet, and empty reply', () => {
  const r = applySuggestion({ name: 'x' }, NEW)
  assert.equal(r.structure.screening.questions.length, 2)
  assert.equal(r.openIndex, 0)
  const same = { screening: { questions: OLD } }
  const e = applySuggestion(same, [])
  assert.equal(e.structure, same)
  assert.equal(e.openIndex, null)
})

test('changing the tag clears the hidden competency; other fields stay', () => {
  const q = { id: 'q1', text: 'Explain a race condition', tag: 'qa', competency: 'technical_depth', expected: 'x', must_ask: true }
  const out = changeTag(q, 'behavioral')
  assert.equal(out.tag, 'behavioral')
  assert.equal('competency' in out, false)
  assert.deepEqual({ ...out, tag: 'qa' }, { id: 'q1', text: q.text, tag: 'qa', expected: 'x', must_ask: true })
  assert.equal(q.competency, 'technical_depth') // the input is not mutated
  assert.equal(JSON.stringify(changeTag({ id: 'q2', text: 't', tag: 'qa' }, 'behavioral')).includes('competency'), false)
  assert.equal(changeTag(q, 'qa'), q) // same tag: nothing changes, the competency stays
})
