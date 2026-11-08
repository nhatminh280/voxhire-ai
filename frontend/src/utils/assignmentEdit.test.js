import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  assignmentProblems,
  blankProblem,
  moveItem,
  toApiAssignment,
  toEditableAssignment,
} from './assignmentEdit.js'

const CODING = {
  type: 'coding',
  summary: 'Two problems',
  coding: { mode: 'dsa', title: 'Two Sum' },
  problems: [
    { mode: 'dsa', title: 'Two Sum', statement: 's', function_name: 'two_sum',
      test_cases: [{ label: 'basic', inputs: [[2, 7], 9], expected: [0, 1] }] },
    { mode: 'dsa', title: 'Reverse', statement: 'r', test_cases: [] },
  ],
}

describe('assignmentEdit', () => {
  it('reads problems[] or the single coding problem', () => {
    assert.equal(assignmentProblems(CODING).length, 2)
    assert.equal(assignmentProblems({ type: 'coding', coding: { title: 'x' } }).length, 1)
    assert.deepEqual(assignmentProblems(null), [])
  })

  it('round-trips a coding test, test cases as JSON text', () => {
    const edit = toEditableAssignment(CODING)
    assert.equal(edit.problems[0].test_cases[0].inputs, '[[2,7],9]')
    edit.problems[0].test_cases[0].expected = '[1, 0]'
    const { errors, body } = toApiAssignment(edit)
    assert.deepEqual(errors, [])
    assert.deepEqual(body.problems[0].test_cases[0], { label: 'basic', inputs: [[2, 7], 9], expected: [1, 0] })
    assert.equal(body.problems.length, 2)
  })

  it('reports malformed test-case JSON before any request', () => {
    const edit = toEditableAssignment(CODING)
    edit.problems[0].test_cases[0].inputs = '[1, 2'
    edit.problems[0].test_cases[0].expected = '{oops}'
    const { errors } = toApiAssignment(edit)
    assert.equal(errors.length, 2)
    assert.match(errors[0], /Problem 1, test 1: inputs are not valid JSON/)
  })

  it('inputs must be an array (one entry per argument)', () => {
    const edit = toEditableAssignment(CODING)
    edit.problems[0].test_cases[0].inputs = '5'
    assert.match(toApiAssignment(edit).errors[0], /must be a JSON array/)
  })

  it('project starter files map back to a dict, duplicates flagged', () => {
    const edit = toEditableAssignment({ type: 'coding', summary: 's',
      problems: [{ mode: 'project', title: 'Form', statement: 's', starter_files: { 'App.js': 'x' } }] })
    edit.problems[0].starter_files.push({ key: 'z', path: 'App.js', content: 'y' })
    const { errors, body } = toApiAssignment(edit)
    assert.match(errors[0], /App.js appears twice/)
    assert.equal(body.problems[0].starter_files['App.js'], 'y')
  })

  it('round-trips a cognitive quiz with letters A-D', () => {
    const edit = toEditableAssignment({ type: 'cognitive', summary: 'q', cognitive: { topic: 'Logic',
      questions: [{ prompt: '2+2?', options: ['3', '4', '5', '6'], answer: 'B' }] } })
    edit.cognitive.questions[0].answer = 'C'
    const { body } = toApiAssignment(edit)
    assert.equal(body.cognitive.questions[0].answer, 'C')
    assert.equal(body.cognitive.questions[0].explanation, null)
  })

  it('moves items within bounds and builds blanks in the draft mode', () => {
    assert.deepEqual(moveItem([1, 2, 3], 0, 1), [2, 1, 3])
    const same = [1, 2]
    assert.equal(moveItem(same, 0, -1), same)
    assert.equal(blankProblem('project').mode, 'project')
  })
})
