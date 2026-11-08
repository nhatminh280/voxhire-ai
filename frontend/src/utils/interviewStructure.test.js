import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  PARTS,
  defaultStructure,
  structureErrors,
  structureSummary,
  toApiSections,
} from './interviewStructure.js'

describe('interview structure v2', () => {
  it('runs the five parts in a fixed order', () => {
    assert.deepEqual(PARTS.map((p) => p.key),
      ['intro', 'technical', 'assignment', 'behavioral', 'candidate_questions'])
  })

  it('serializes to the backend sections, cleaning lists', () => {
    const s = defaultStructure()
    s.technical.questions = ['  Why Postgres? ', 'why postgres?', '']
    s.technical.aiQuestions = '0'
    s.candidate_questions.facts = ['Hybrid work', ' ']
    s.assignment = { ...s.assignment, kind: 'cognitive', codingMode: 'project', count: '12', difficulty: 'hard' }
    s.intro.enabled = false
    const api = toApiSections(s)
    assert.deepEqual(api.technical, { enabled: true, minutes: 15, ai_questions: 0, questions: ['Why Postgres?'] })
    assert.deepEqual(api.candidate_questions, { enabled: true, minutes: 5, facts: ['Hybrid work'] })
    assert.deepEqual(api.assignment, {
      enabled: true, minutes: 30, kind: 'cognitive', coding_mode: 'auto', difficulty: 'hard', count: 12,
    })
    assert.equal(api.intro.enabled, false)
  })

  it('flags what cannot be submitted', () => {
    const s = defaultStructure()
    assert.deepEqual(structureErrors(s), [])
    s.technical.aiQuestions = '0'
    assert.match(structureErrors(s)[0], /Technical: add your own questions/)
    s.technical.questions = ['Q?']
    s.assignment.codingMode = 'project'
    s.assignment.count = '3'
    assert.match(structureErrors(s)[0], /problems must be between 1 and 2/)
    for (const key of ['technical', 'behavioral', 'assignment']) s[key].enabled = false
    assert.match(structureErrors(s)[0], /at least one of Technical/)
  })

  it('summarizes the enabled parts with the total time', () => {
    const s = defaultStructure()
    s.behavioral.enabled = false
    s.technical.questions = ['A?', 'B?']
    const { rows, total, skipped } = structureSummary(s)
    assert.deepEqual(rows.map((r) => r.key), ['intro', 'technical', 'assignment', 'candidate_questions'])
    assert.equal(total, 55)
    assert.deepEqual(skipped, ['Behavioural'])
    assert.match(rows[1].details[0], /2 questions of yours/)
    assert.match(rows[3].details[0], /defers every question to HR/)
  })
})
