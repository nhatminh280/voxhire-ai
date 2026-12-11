import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createOnce } from './once.js'

test('a second call while the first runs does not run fn again', async () => {
  const once = createOnce()
  let runs = 0
  const fn = async () => { runs += 1; await new Promise((r) => setTimeout(r, 10)); return 'ok' }
  const a = once.run(fn)
  const b = once.run(fn)
  assert.equal(b, undefined)
  assert.equal(await a, 'ok')
  assert.equal(runs, 1)
})

test('after the first call settles, run works again only once reset is called', async () => {
  const once = createOnce()
  let runs = 0
  const fn = async () => { runs += 1 }
  await once.run(fn)
  assert.equal(once.run(fn), undefined)
  once.reset()
  await once.run(fn)
  assert.equal(runs, 2)
})

test('a failing fn can be retried after reset and the error reaches the caller', async () => {
  const once = createOnce()
  await assert.rejects(once.run(async () => { throw new Error('boom') }), /boom/)
  once.reset()
  assert.equal(await once.run(async () => 7), 7)
})
