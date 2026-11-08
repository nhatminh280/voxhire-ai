import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import { hrQuestionParts, mergeHrItems, upsertHrItem, withHrQuestions } from './hrQuestions.js'

const PLAN = [
  { id: 'p1', kind: 'intro', title: 'Intro' },
  { id: 'p2', kind: 'quiz', title: 'Checks' },
  { id: 'p3', kind: 'qa', title: 'Core' },
  { id: 'p4', kind: 'coding', title: 'Code' },
]

describe('hrQuestionParts — Orchestrator (vi)', () => {
  it('only the running / upcoming Q&A part is selectable', () => {
    const parts = hrQuestionParts({
      progress: {
        accepts_hr_questions: true,
        parts: [
          { phase: 'quiz', status: 'done' },
          { phase: 'qa', status: 'current' },
          { phase: 'project', status: 'upcoming' },
        ],
      },
    })
    assert.deepEqual(parts.map((p) => [p.id, p.selectable, p.reason]), [
      ['quiz', false, 'Already over'],
      ['qa', true, null],
      ['project', false, 'Coding problems are fixed'],
    ])
    assert.equal(parts[2].kind, 'coding')
  })

  it('Q&A in its last minutes is not selectable', () => {
    const parts = hrQuestionParts({
      progress: { accepts_hr_questions: false, parts: [{ phase: 'qa', status: 'current' }] },
    })
    assert.equal(parts[0].selectable, false)
    assert.equal(parts[0].reason, 'Last minutes of Q&A')
  })
})

describe('hrQuestionParts — question engine (en)', () => {
  it('places the paced phases against the engine progress', () => {
    const parts = hrQuestionParts({
      planPhases: PLAN, engineOn: true, phaseProgress: { currentPhaseId: 'p3', finished: false },
    })
    assert.deepEqual(parts.map((p) => [p.id, p.status, p.selectable]), [
      ['p2', 'done', false],
      ['p3', 'current', true],
    ])
  })

  it('before the first question everything is upcoming; after the last, done', () => {
    const before = hrQuestionParts({ planPhases: PLAN, engineOn: true, phaseProgress: { currentPhaseId: null } })
    assert.deepEqual(before.map((p) => p.status), ['upcoming', 'upcoming'])
    const after = hrQuestionParts({ planPhases: PLAN, engineOn: true, phaseProgress: { currentPhaseId: 'p3', finished: true } })
    assert.deepEqual(after.map((p) => p.selectable), [false, false])
  })

  it('without the engine nothing is selectable', () => {
    const parts = hrQuestionParts({ planPhases: PLAN, engineOn: false, phaseProgress: {} })
    assert.ok(parts.every((p) => !p.selectable && p.reason === 'No question queue in this session'))
  })
})

describe('HR queue items', () => {
  it('the room list wins for known ids; local entries stay until then', () => {
    const local = [{ id: 'a', status: 'pending' }, { id: 'b', status: 'sending' }]
    const merged = mergeHrItems(local, [{ id: 'a', status: 'queued' }])
    assert.deepEqual(merged, [{ id: 'a', status: 'queued' }, { id: 'b', status: 'sending' }])
  })

  it('upsert updates in place or appends', () => {
    const items = upsertHrItem([{ id: 'a', status: 'sending', text: 'x' }], { id: 'a', status: 'pending' })
    assert.deepEqual(items, [{ id: 'a', status: 'pending', text: 'x' }])
    assert.equal(upsertHrItem(items, { id: 'b' }).length, 2)
  })
})

describe('withHrQuestions', () => {
  it('appends accepted HR questions to the end of their phase', () => {
    const phases = [{ id: 'p3', kind: 'qa', questions: [{ id: 'qa-1', text: 'Why us?' }] }]
    const out = withHrQuestions(phases, [
      { id: 'hr-1', phase: 'p3', text: 'Remote work?', status: 'queued' },
      { id: 'hr-2', phase: 'p3', text: 'Refused', status: 'rejected' },
    ])
    assert.deepEqual(out[0].questions.map((q) => q.id), ['qa-1', 'hr-1'])
    assert.equal(out[0].questions[1].text, 'HR · Remote work?')
    assert.equal(withHrQuestions(phases, []), phases)
  })
})
