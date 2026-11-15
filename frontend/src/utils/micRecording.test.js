import test from 'node:test'
import assert from 'node:assert/strict'
import { createChunkQueue, pickAudioMime, recordingFields } from './micRecording.js'

const part = (text) => new Blob([text])
const toBlob = (parts) => new Blob(parts, { type: 'audio/webm' })
const read = (blob) => blob.text()

test('the fields of a part follow the recording contract', () => {
  assert.deepEqual(recordingFields({
    recordingId: 'r-1', speaker: 'interviewer', displayName: 'Lan', identity: 'iv-1a2b3c4d',
    startedAt: 1000.5, now: 1030,
  }), {
    recording_id: 'r-1', kind: 'audio', speaker: 'interviewer', started_at: '1000.5',
    client_now: '1030', display_name: 'Lan', identity: 'iv-1a2b3c4d',
  })
  const bare = recordingFields({ recordingId: 'r-2', speaker: 'candidate', startedAt: 1, now: 2 })
  assert.equal('display_name' in bare || 'identity' in bare, false)
})

test('the browser picks opus in webm first', () => {
  assert.equal(pickAudioMime((t) => t.startsWith('audio/webm')), 'audio/webm;codecs=opus')
  assert.equal(pickAudioMime((t) => t === 'audio/mp4'), 'audio/mp4')
  assert.equal(pickAudioMime(() => false), '')
  assert.equal(pickAudioMime(undefined), '')
})

test('chunks go out in order and the rest goes in the final upload', async () => {
  const sent = []
  const q = createChunkQueue({
    sendChunk: async (blob) => sent.push(['chunk', await read(blob)]),
    sendFinal: async (blob, opts) => sent.push(['final', await read(blob), opts]),
    toBlob,
  })
  q.add(part('a'))
  q.add(part('b'))
  await q.flush()
  q.add(part('c'))
  q.add(new Blob([])) // an empty timeslice is skipped
  q.flush() // still in flight when the recording ends
  q.add(part('d'))
  await q.finish({ keepalive: false })
  q.add(part('late')) // after the end: dropped
  await q.flush()
  // the in-flight flush takes everything recorded when it runs; the final
  // upload may be empty then (the server already holds the chunks)
  assert.deepEqual(sent, [['chunk', 'ab'], ['chunk', 'cd'], ['final', '', { keepalive: false }]])
})

test('a failed chunk is resent with the next one, never lost or reordered', async () => {
  const sent = []
  const errors = []
  let fail = true
  const q = createChunkQueue({
    sendChunk: async (blob) => {
      if (fail) {
        fail = false
        throw new Error('offline')
      }
      sent.push(await read(blob))
    },
    sendFinal: async (blob) => sent.push(`final:${await read(blob)}`),
    toBlob,
    onError: (e) => errors.push(e.message),
  })
  q.add(part('1'))
  await q.flush()
  assert.equal(q.pending, 1)
  q.add(part('2'))
  await q.flush()
  q.add(part('3'))
  await q.finish()
  assert.deepEqual(sent, ['12', 'final:3'])
  assert.deepEqual(errors, ['offline'])
})

test('nothing recorded means no final upload; a failing final never rejects', async () => {
  const calls = []
  const empty = createChunkQueue({
    sendChunk: async () => calls.push('chunk'), sendFinal: async () => calls.push('final'), toBlob,
  })
  await empty.flush()
  await empty.finish()
  assert.deepEqual(calls, [])

  const errors = []
  const broken = createChunkQueue({
    sendChunk: async () => {},
    sendFinal: async () => { throw new Error('500') },
    toBlob,
    onError: (e) => errors.push(e.message),
  })
  broken.add(part('x'))
  await broken.finish()
  assert.deepEqual(errors, ['500'])
  assert.equal(await broken.finish(), undefined) // a second finish is a no-op
})
