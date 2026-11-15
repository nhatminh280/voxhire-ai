import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { bankRef, hasMinutes, newPhase, toStructure } from './structure.js'

describe('session structure', () => {
  it('keeps AI-led voice phases untimed', () => {
    assert.equal(hasMinutes('ai_led', 'qa'), false)
    assert.equal(hasMinutes('ai_led', 'coding'), true)
    assert.equal(hasMinutes('human_led', 'qa'), true)
  })

  it('gives new phases unique ids', () => {
    assert.equal(newPhase([{ id: 'p1' }, { id: 'p2' }]).id, 'p3')
    assert.equal(newPhase([{ id: 'p2' }]).id, 'p3')
  })

  it('builds the PUT body: drops forbidden minutes and refs of the wrong kind', () => {
    const body = toStructure('ai_led', [
      { id: 'a', kind: 'qa', minutes: '10', refs: { question_set: 'q@1', problems: ['x@1'] } },
      { id: 'b', kind: 'coding', minutes: '20', refs: { problems: ['p@2'] } },
      { id: 'c', kind: 'closing', minutes: null, refs: null },
    ])
    assert.deepEqual(body.phases, [
      { id: 'a', kind: 'qa', minutes: null, refs: { question_set: 'q@1' } },
      { id: 'b', kind: 'coding', minutes: 20, refs: { problems: ['p@2'] } },
      { id: 'c', kind: 'closing', minutes: null, refs: null },
    ])
  })

  it('references bank items by id@version', () => {
    assert.equal(bankRef({ id: 'abc', version: 3 }), 'abc@3')
  })
})
