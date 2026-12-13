import test from 'node:test'
import assert from 'node:assert/strict'
import { factCount, factsToText, textToFacts } from './closingFacts.js'

test('facts round-trip through the textarea, one per line', () => {
  const facts = ['Lương 15–20 triệu', 'Làm việc tại Quận 1']
  assert.equal(factsToText(facts), 'Lương 15–20 triệu\nLàm việc tại Quận 1')
  assert.deepEqual(textToFacts(factsToText(facts)), facts)
})

test('a trailing newline is kept so HR can start the next fact', () => {
  assert.deepEqual(textToFacts('a\n'), ['a', ''])
  assert.equal(factsToText(textToFacts('a\n')), 'a\n')
})

test('missing or bad input gives an empty text and no facts', () => {
  assert.equal(factsToText(undefined), '')
  assert.equal(factsToText('x'), '')
  assert.equal(factCount(undefined), 0)
  assert.equal(factCount(['a', '  ', '', 'b']), 2)
})
