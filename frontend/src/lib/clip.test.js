import { test } from 'node:test'
import assert from 'node:assert/strict'
import { clipHash, clipMemory, copiedText } from './clip.js'

const CODE = 'def solve(a, b):\n    return a + b\n'

test('hash: same text whatever the line ends and outer blanks, different text differs', () => {
  assert.equal(clipHash(CODE), clipHash(CODE.replace(/\n/g, '\r\n')))
  assert.equal(clipHash(CODE), clipHash(`  ${CODE}\n\n`))
  assert.notEqual(clipHash(CODE), clipHash(CODE.replace('+', '-')))
  assert.ok(Number.isSafeInteger(clipHash(CODE)))
})

test('memory: a paste of the last editor copy is internal', () => {
  const m = clipMemory()
  assert.equal(m.isInternal(CODE), false) // nothing copied yet
  m.remember(CODE)
  assert.equal(m.isInternal(CODE.replace(/\n/g, '\r\n')), true)
  assert.equal(m.isInternal('import os\nos.system("x")'), false) // something else from outside
})

test('memory: only the last copy counts, a copy outside the editor forgets it, blanks never match', () => {
  const m = clipMemory()
  m.remember(CODE)
  m.remember('other code')
  assert.equal(m.isInternal(CODE), false)
  m.forget()
  assert.equal(m.isInternal('other code'), false)
  m.remember('   ')
  assert.equal(m.isInternal(''), false)
})

test('copied text: clipboard data, else the text field selection, else nothing', () => {
  assert.equal(copiedText({ clipboardData: { getData: (t) => (t === 'text/plain' ? 'abc' : '') } }), 'abc')
  assert.equal(copiedText({ clipboardData: { getData: () => '' }, target: { value: 'hello world', selectionStart: 6, selectionEnd: 11 } }), 'world')
  assert.equal(copiedText({ target: { value: 'x', selectionStart: 0, selectionEnd: 0 } }), '')
  assert.equal(copiedText(undefined), '')
})
