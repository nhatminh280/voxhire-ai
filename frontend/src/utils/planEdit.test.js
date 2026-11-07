// HR hand edit of a draft's question set (issue 4B).

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  blankQuestion,
  editProblems,
  isDirty,
  moveItem,
  toApiEdit,
  toEditable,
} from './planEdit.js'

const PLAN = {
  phases: [
    {
      id: 'phase-1',
      kind: 'qa',
      title: 'Core',
      questions: [
        { id: 'qa-1', text: 'Why us?', required: true },
        { id: 'qa-2', text: 'Explain CAP.', competency: 'Distributed systems' },
      ],
    },
    {
      id: 'phase-2',
      kind: 'wrapup',
      title: 'Wrap-up',
      questions: [{ id: 'wrapup-1', text: 'Questions?' }],
    },
  ],
}

describe('toEditable / toApiEdit', () => {
  it('locks must-ask questions and never sends them', () => {
    const phases = toEditable(PLAN)
    assert.deepEqual(
      phases[0].locked.map((q) => q.text),
      ['Why us?'],
    )
    assert.deepEqual(toApiEdit(phases), {
      phases: [
        {
          id: 'phase-1',
          questions: [{ text: 'Explain CAP.', competency: 'Distributed systems' }],
        },
        { id: 'phase-2', questions: [{ text: 'Questions?' }] },
      ],
    })
  })

  it('drops blank rows and trims text', () => {
    const phases = toEditable(PLAN)
    phases[1].questions = [
      { ...blankQuestion(), text: '  Anything else?  ' },
      blankQuestion(),
    ]
    assert.deepEqual(toApiEdit(phases).phases[1].questions, [
      { text: 'Anything else?' },
    ])
  })

  it('a plan without phases has nothing to edit', () => {
    assert.deepEqual(toEditable({ phases: null }), [])
  })
})

describe('editProblems', () => {
  it('is empty for an untouched plan', () => {
    assert.deepEqual(editProblems(toEditable(PLAN)), [])
  })

  it('flags an empty phase, but a must-ask question keeps one alive', () => {
    const phases = toEditable(PLAN)
    phases[0].questions = []
    phases[1].questions = [blankQuestion()]
    assert.deepEqual(editProblems(phases), [
      '"Wrap-up" needs at least one question.',
    ])
  })

  it('flags duplicates across phases, must-ask included', () => {
    const phases = toEditable(PLAN)
    phases[1].questions = [{ ...blankQuestion(), text: 'why  US?' }]
    assert.deepEqual(editProblems(phases), ['Duplicate question: "why  US?"'])
  })

  it('flags too many questions and too long a question', () => {
    const phases = toEditable(PLAN)
    phases[1].questions = Array.from({ length: 11 }, (_, i) => ({
      ...blankQuestion(),
      text: `Q${i}?`,
    }))
    phases[0].questions = [{ ...blankQuestion(), text: 'x'.repeat(501) }]
    assert.deepEqual(editProblems(phases), [
      'A question is longer than 500 characters.',
      '"Wrap-up" has more than 10 questions.',
    ])
  })
})

describe('helpers', () => {
  it('moveItem swaps neighbours and ignores out-of-range moves', () => {
    assert.deepEqual(moveItem(['a', 'b', 'c'], 0, 1), ['b', 'a', 'c'])
    const list = ['a', 'b']
    assert.equal(moveItem(list, 0, -1), list)
    assert.equal(moveItem(list, 1, 1), list)
  })

  it('isDirty sees edits, not blank rows', () => {
    const phases = toEditable(PLAN)
    assert.equal(isDirty(PLAN, phases), false)
    phases[1].questions = [...phases[1].questions, blankQuestion()]
    assert.equal(isDirty(PLAN, phases), false)
    phases[0].questions = moveItem(phases[0].questions, 0, 1)
    phases[1].questions[0] = { ...phases[1].questions[0], text: 'Any questions?' }
    assert.equal(isDirty(PLAN, phases), true)
  })
})
