import { test } from 'node:test'
import assert from 'node:assert/strict'
import { bucketUploader } from './bucketUploader.js'

const text = async (b) => Buffer.from(await b.arrayBuffer()).toString()

function fakeBackend({ failPuts = [] } = {}) {
  const pings = []
  const puts = []
  let putN = 0
  return {
    pings,
    puts,
    ping: async (done) => { pings.push(done); return { part: done + 1, urls: [`u${done + 1}`, `u${done + 2}`] } },
    put: async (url, blob, hiding) => {
      const n = putN++
      puts.push({ url, body: await text(blob), hiding })
      return !failPuts.includes(n)
    },
  }
}

const start = (be) => bucketUploader({ part_bytes: 4, part: 1, urls: ['u1', 'u2'] }, be)

test('full parts go up in order, a chunk that fills none pings, end sends the rest as the last part', async () => {
  const be = fakeBackend()
  const up = start(be)
  await up.data(new Blob(['ab']))
  assert.deepEqual(be.puts, [])
  assert.deepEqual(be.pings, [0]) // the heartbeat
  await up.data(new Blob(['cdefghij']))
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u1', 'abcd'], ['u2', 'efgh']])
  await up.end()
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u1', 'abcd'], ['u2', 'efgh'], ['u3', 'ij']])
  assert.equal(up.done, 3)
  assert.equal(be.pings.at(-1), 3) // the backend saw every part counted
})

test('a refused PUT asks for a fresh URL and retries the same part once', async () => {
  const be = fakeBackend({ failPuts: [0] })
  const up = start(be)
  await up.data(new Blob(['abcd']))
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u1', 'abcd'], ['u1', 'abcd']])
  assert.equal(up.done, 1)
})

test('a part refused twice leaves a gap and the next part keeps its own number', async () => {
  const be = fakeBackend({ failPuts: [0, 1] })
  const up = start(be)
  await up.data(new Blob(['abcdefgh']))
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u1', 'abcd'], ['u1', 'abcd'], ['u2', 'efgh']])
  assert.equal(up.done, 2)
})

test('a failing ping does not stop the parts after it', async () => {
  const be = fakeBackend()
  let fail = true
  const ping = be.ping
  be.ping = async (done) => { if (fail) { fail = false; throw new Error('503') } return ping(done) }
  const up = start(be)
  await up.data(new Blob(['ab'])) // heartbeat ping throws: swallowed
  await up.data(new Blob(['cd']))
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u1', 'abcd']])
})

test('pagehide sends what is held on the two URLs it already has, as keepalive', async () => {
  const be = fakeBackend()
  const up = start(be)
  await up.data(new Blob(['abcd'])) // part 1 up; now holds u2, u3
  up.data(new Blob(['efghij']), true) // after pagehide: one full part spilled + 'ij'
  assert.equal(up.hide(), 2)
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(be.puts.slice(1).map((p) => [p.url, p.body, p.hiding]), [['u2', 'efgh', true], ['u3', 'ij', true]])
})

test('pagehide during a PUT skips the URL that PUT is using', async () => {
  const be = fakeBackend()
  let release
  const slowPut = be.put
  be.put = (url, blob, hiding) => (hiding ? slowPut(url, blob, hiding) : new Promise((r) => { release = () => r(slowPut(url, blob, hiding)) }))
  const up = start(be)
  up.data(new Blob(['abcd'])) // part 1 in flight on u1
  await new Promise((r) => setTimeout(r, 0))
  up.data(new Blob(['ef']), true)
  assert.equal(up.hide(), 1)
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(be.puts.map((p) => [p.url, p.body]), [['u2', 'ef']])
  release()
})
