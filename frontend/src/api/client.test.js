import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { apiFetch } from './client.js'

function fakeFetch(script) {
  const calls = []
  const impl = async (url, init) => {
    calls.push({ url, init })
    const next = script.shift()
    if (next instanceof Error) throw next
    return { status: next, ok: next < 400 }
  }
  return { impl, calls }
}
const noSleep = async () => {}

describe('apiFetch', () => {
  it('retries an idempotent call on 5xx and network errors, then succeeds', async () => {
    const f = fakeFetch([503, new Error('offline'), 200])
    const res = await apiFetch('/x', { method: 'PUT', fetchImpl: f.impl, sleep: noSleep })
    assert.equal(res.status, 200)
    assert.equal(f.calls.length, 3)
  })

  it('sends a plain POST once', async () => {
    const f = fakeFetch([503])
    const res = await apiFetch('/x', { method: 'POST', fetchImpl: f.impl, sleep: noSleep })
    assert.equal(res.status, 503)
    assert.equal(f.calls.length, 1)
  })

  it('retries a POST with an event id and sends it as X-Event-Id every time', async () => {
    const f = fakeFetch([502, 200])
    await apiFetch('/x', {
      method: 'POST', eventId: 'e-1', headers: { A: '1' }, fetchImpl: f.impl, sleep: noSleep,
    })
    assert.equal(f.calls.length, 2)
    for (const c of f.calls) assert.deepEqual(c.init.headers, { A: '1', 'X-Event-Id': 'e-1' })
  })

  it('does not retry a client error', async () => {
    const f = fakeFetch([404])
    await apiFetch('/x', { fetchImpl: f.impl, sleep: noSleep })
    assert.equal(f.calls.length, 1)
  })

  it('gives up after the last delay and returns the last response', async () => {
    const f = fakeFetch([500, 500, 500, 500])
    const slept = []
    const res = await apiFetch('/x', {
      fetchImpl: f.impl, sleep: async (ms) => { slept.push(ms) },
    })
    assert.equal(res.status, 500)
    assert.deepEqual(slept, [500, 1000, 2000])
  })

  it('rethrows the last network error', async () => {
    const f = fakeFetch([new Error('a'), new Error('b'), new Error('c'), new Error('d')])
    await assert.rejects(apiFetch('/x', { fetchImpl: f.impl, sleep: noSleep }), /d/)
  })
})
