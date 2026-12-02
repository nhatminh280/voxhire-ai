import { test } from 'node:test'
import assert from 'node:assert/strict'
import { NEED_JD_OR_CV, SUGGEST_FAILED, appendSuggested, applySuggestion, changeTag, existingTexts, requestSuggestion, suggestErrorText } from './suggest.js'

const OLD = [
  { id: 'q1', text: 'Tell me about yourself', tag: 'behavioral', must_ask: true },
  { id: 'q2', text: '  What is a mutex?  ', tag: 'qa', must_ask: true },
]
const NEW = [
  { text: 'Explain a race condition', tag: 'qa', expected: 'shared state', competency: 'problem_solving', must_ask: false, followup: 'auto', est_minutes: 3 },
  { text: 'A time you disagreed with a lead', tag: 'behavioral', expected: 'STAR', competency: 'collaboration', must_ask: false, followup: 'auto', est_minutes: 3 },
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
  assert.equal(a.competency, 'problem_solving')
  assert.equal(a.expected, 'shared state')
  assert.equal(a.must_ask, false) // AI suggestions are not must-ask until HR ticks them (03/12)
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

// requestSuggestion: the flow behind the click. `box.now` is what the editor holds at each moment (the `latest` ref).
const flow = (box, reply, over = {}) => requestSuggestion({
  sid: 's1', existing: [], post: async () => reply(), getNow: () => box.now, isAlive: () => true, ...over,
})
const editor = (questions, over = {}) => ({ sid: 's1', disabled: false, structure: { screening: { questions } }, ...over })

test('requestSuggestion: merges into the editor as it is when the reply lands, not as it was at click time', async () => {
  const box = { now: editor(OLD) }
  const out = await flow(box, () => {
    // HR keeps working during the wait: edits one question, adds another
    box.now = editor([{ ...OLD[0], text: 'edited while waiting' }, OLD[1], { id: 'q9', text: 'typed meanwhile' }])
    return { questions: NEW }
  })
  assert.equal(out.kind, 'added')
  const texts = out.structure.screening.questions.map((q) => q.text)
  assert.deepEqual(texts, ['edited while waiting', OLD[1].text, 'typed meanwhile', NEW[0].text, NEW[1].text])
  assert.equal(out.openIndex, 3)
})

test('requestSuggestion: hands back the onChange of the snapshot it merged into', async () => {
  const onChange = () => {}
  const out = await flow({ now: editor(OLD, { onChange }) }, () => ({ questions: NEW }))
  assert.equal(out.onChange, onChange)
})

test('requestSuggestion: reads the editor after the wait, not before the request', async () => {
  let reads = 0
  const box = { now: editor(OLD) }
  const out = await flow(box, () => ({ questions: NEW }), { getNow: () => { reads += 1; return box.now } })
  assert.equal(reads, 1)
  assert.equal(out.kind, 'added')
  let postDone = false
  await requestSuggestion({
    sid: 's1', existing: [], post: async () => { postDone = true; return { questions: NEW } },
    getNow: () => { assert.equal(postDone, true); return box.now }, isAlive: () => true,
  })
})

test('requestSuggestion: another phase opened or the panel closed meanwhile -> nothing is added', async () => {
  const other = await flow({ now: editor(OLD, { sid: 's2' }) }, () => ({ questions: NEW }))
  assert.deepEqual(other, { kind: 'stale' })
  const gone = await flow({ now: editor(OLD) }, () => ({ questions: NEW }), { isAlive: () => false })
  assert.deepEqual(gone, { kind: 'stale' })
})

test('requestSuggestion: locked meanwhile -> not added, HR is told', async () => {
  const box = { now: editor(OLD) }
  const out = await flow(box, () => { box.now = editor(OLD, { disabled: true }); return { questions: NEW } })
  assert.deepEqual(out, { kind: 'locked' })
})

test('requestSuggestion: empty or odd reply adds nothing; a failed request propagates', async () => {
  assert.deepEqual(await flow({ now: editor(OLD) }, () => ({ questions: [] })), { kind: 'empty' })
  assert.deepEqual(await flow({ now: editor(OLD) }, () => null), { kind: 'empty' })
  const err = Object.assign(new Error('x'), { status: 503 })
  await assert.rejects(requestSuggestion({
    sid: 's1', existing: [], post: async () => { throw err }, getNow: () => editor(OLD), isAlive: () => true,
  }), (e) => e === err)
})

test('requestSuggestion: sends the sid and the existing texts to the request', async () => {
  const seen = []
  await requestSuggestion({
    sid: 's1', existing: ['a?'], post: async (...args) => { seen.push(args); return { questions: [] } },
    getNow: () => editor(OLD), isAlive: () => true,
  })
  assert.deepEqual(seen, [['s1', ['a?']]])
})

test('suggestErrorText: no JD and no CV gets its own message; other errors keep theirs', () => {
  const errText = (e) => `text:${e.detail}`
  const err = (status, detail) => Object.assign(new Error('x'), { status, detail })
  assert.equal(suggestErrorText(err(422, 'need_jd_or_cv'), errText), NEED_JD_OR_CV)
  assert.equal(NEED_JD_OR_CV, 'Add and save a JD or CV in the case first so the AI can suggest questions')
  assert.equal(suggestErrorText(err(422, 'not_screening'), errText), 'text:not_screening')
  assert.equal(suggestErrorText(err(409, 'content_locked'), errText), 'text:content_locked')
  assert.equal(suggestErrorText(err(503, 'ai_unavailable'), errText), SUGGEST_FAILED)
  assert.equal(suggestErrorText(err(409, 'need_jd_or_cv'), errText), 'text:need_jd_or_cv') // only the 422 is the new case
  assert.equal(suggestErrorText(new TypeError('network'), errText), SUGGEST_FAILED)
  assert.equal(suggestErrorText(undefined, errText), SUGGEST_FAILED)
})

test('requestSuggestion: the need_jd_or_cv error propagates and maps to the new toast', async () => {
  const err = Object.assign(new Error('need_jd_or_cv'), { status: 422, detail: 'need_jd_or_cv' })
  await assert.rejects(requestSuggestion({
    sid: 's1', existing: [], post: async () => { throw err }, getNow: () => editor(OLD), isAlive: () => true,
  }), (e) => suggestErrorText(e, String) === NEED_JD_OR_CV)
})
