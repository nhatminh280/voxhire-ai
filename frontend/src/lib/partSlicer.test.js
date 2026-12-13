import { test } from 'node:test'
import assert from 'node:assert/strict'
import { partSlicer } from './partSlicer.js'

const text = async (b) => Buffer.from(await b.arrayBuffer()).toString()

test('parts are exactly partBytes, in order, the rest is kept for the last part', async () => {
  const s = partSlicer(4)
  assert.deepEqual(s.push(new Blob(['ab'])), [])
  assert.equal(s.size, 2)
  const parts = s.push(new Blob(['cdefghij']))
  assert.deepEqual(await Promise.all(parts.map(text)), ['abcd', 'efgh'])
  assert.equal(s.size, 2)
  assert.equal(await text(s.rest()), 'ij')
  assert.equal(s.rest(), null)
  assert.equal(s.size, 0)
})

test('a push that lands exactly on a part boundary leaves nothing behind', async () => {
  const s = partSlicer(3)
  assert.deepEqual(await Promise.all(s.push(new Blob(['abc'])).map(text)), ['abc'])
  assert.equal(s.rest(), null)
})

test('one big blob yields several parts', async () => {
  const s = partSlicer(2)
  assert.deepEqual(await Promise.all(s.push(new Blob(['abcdefg'])).map(text)), ['ab', 'cd', 'ef'])
  assert.equal(await text(s.rest()), 'g')
})
