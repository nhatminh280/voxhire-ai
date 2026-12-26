import { test } from 'node:test'
import assert from 'node:assert/strict'
import { candidateQuestionsOf } from './candidateQuestions.js'

const qs = [{ text: 'Is it remote?', t: 5, jump: null }, { text: '  ', t: 6 }, { text: 'Salary?', t: 7 }]

test('Phase 2 AI-led lists the non-blank questions in order', () => {
  const out = candidateQuestionsOf({ type: 'screening', mode: 'ai_led', candidate_questions: qs })
  assert.deepEqual(out.map((q) => q.text), ['Is it remote?', 'Salary?'])
})

test('no section when empty, missing, or not Phase 2 AI-led', () => {
  assert.deepEqual(candidateQuestionsOf({ type: 'screening', mode: 'ai_led', candidate_questions: [] }), [])
  assert.deepEqual(candidateQuestionsOf({ type: 'screening', mode: 'ai_led' }), [])
  assert.deepEqual(candidateQuestionsOf({ type: 'screening', mode: 'human_led', candidate_questions: qs }), [])
  assert.deepEqual(candidateQuestionsOf({ type: 'interview', mode: 'ai_led', candidate_questions: qs }), [])
  assert.deepEqual(candidateQuestionsOf(null), [])
})
