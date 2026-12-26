import { test } from 'node:test'
import assert from 'node:assert/strict'
import { codeReviewFor, CRITERIA, criterionLabel, integrityNote, itemComment, MODES, modeLabel, RATINGS, ratingLabel } from './report.js'
import { hasKey, translate } from './i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'

const DICTS = { en, vi }
const tVi = (k, v) => translate(DICTS, 'vi', k, v)
const covers = (prefix, codes) => {
  const missing = []
  for (const lang of ['en', 'vi']) for (const c of codes) if (!hasKey(DICTS, lang, `${prefix}.${c}`)) missing.push(`${lang}:${prefix}.${c}`)
  assert.deepEqual(missing, [])
}

test('every criterion key has report.criteria.<key> in en and vi', () => covers('report.criteria', CRITERIA))
test('every phase mode has report.modes.<mode> in en and vi', () => covers('report.modes', MODES))
test('every scorecard rating key has interviewer.scorecard.comp.<key>', () => covers('interviewer.scorecard.comp', RATINGS))

test('labels come from the dictionary, unknown codes are humanized', () => {
  assert.equal(criterionLabel('technical_depth', tVi, 'Technical depth'), vi.report.criteria.technical_depth)
  assert.equal(criterionLabel('custom_key', tVi, 'Custom'), 'Custom')
  assert.equal(criterionLabel('custom_key', tVi), 'custom key')
  assert.equal(ratingLabel('problem_solving', tVi), vi.interviewer.scorecard.comp.problem_solving)
  assert.equal(ratingLabel('domain_knowledge', tVi), vi.report.criteria.domain_knowledge)
  assert.equal(modeLabel('ai_led', tVi), vi.report.modes.ai_led)
  assert.equal(modeLabel('weird_mode', tVi), 'weird mode')
})

test('fixed backend tokens are translated, free text is kept', () => {
  assert.equal(itemComment({ asked: false, comment: 'Not asked' }, tVi), '')
  assert.equal(itemComment({ asked: true, score: null, comment: 'Not scored by the Inspector' }, tVi), vi.report.notScored)
  assert.equal(itemComment({ asked: true, score: 7, comment: 'Clear answer.' }, tVi), 'Clear answer.')
  assert.equal(integrityNote('Not proctored.', tVi), vi.report.notProctored)
  assert.equal(integrityNote('2 moments, low risk', tVi), '2 moments, low risk')
  assert.equal(integrityNote('', tVi), '')
})

test('codeReviewFor finds the task review in report.oa.coding and keeps only what can be shown', () => {
  const rep = { score: 40, oa: { coding: [
    { task_id: 'c1', passed: 1, total: 4, ai_review: { approach: ' Closed form. ', quality: 'Tidy.', failure_cause: 'n - 1',
      snippets: [{ code: 'print(n)', note: ' off by one ' }, { code: '  ' }, null, { note: 'no code' }] } },
    { task_id: 'c2', passed: 0, total: 1 },
    { task_id: 'c3', ai_review: { approach: '', quality: null, snippets: [] } },
  ] } }
  assert.deepEqual(codeReviewFor(rep, 'c1'), { approach: 'Closed form.', quality: 'Tidy.', failureCause: 'n - 1',
    snippets: [{ code: 'print(n)', note: 'off by one' }] })
  assert.equal(codeReviewFor(rep, 'c2'), null)
  assert.equal(codeReviewFor(rep, 'c3'), null)
  assert.equal(codeReviewFor(rep, 'c9'), null)
  assert.equal(codeReviewFor(null, 'c1'), null)
  assert.equal(codeReviewFor({ oa: { coding: 'x' } }, 'c1'), null)
})

test('the code review labels exist in en and vi', () => covers('report.codeReview', ['title', 'note', 'approach', 'quality', 'failureCause', 'snippets']))
