import test from 'node:test'
import assert from 'node:assert/strict'
import { LIST_EVENTS, debounced } from './liveReload.js'

test('the noisy integrity event does not reload the list', () => {
  assert.equal(LIST_EVENTS.has('integrity'), false)
  assert.equal(LIST_EVENTS.has('phase_changed'), true)
  assert.equal(LIST_EVENTS.has('integrity_updated'), true)
})

test('the AI code review landing after the report does not reload the case list (it shows no review)', () => {
  assert.equal(LIST_EVENTS.has('code_review_ready'), false)
})

test('five events inside one second make one call', async () => {
  let n = 0
  const run = debounced(() => { n += 1 }, 50)
  for (let i = 0; i < 5; i += 1) run()
  await new Promise((r) => setTimeout(r, 120))
  assert.equal(n, 1)
})

test('cancel drops a pending call', async () => {
  let n = 0
  const run = debounced(() => { n += 1 }, 20)
  run()
  run.cancel()
  await new Promise((r) => setTimeout(r, 60))
  assert.equal(n, 0)
})
