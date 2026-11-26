import { test } from 'node:test'
import assert from 'node:assert/strict'
import { eventLabel, formatServerCheck, notCheckedText, pct, splitEvents } from './integrity.js'

test('server check: seen with confidence', () => assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: 0.917 }), 'Server: seen (confidence 92%)'))
test('server check: not seen', () => assert.equal(formatServerCheck({ server_check: 'not_seen', server_confidence: 0.8 }), 'Server: not seen (confidence 80%)'))
test('server check: seen without confidence', () => assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: null }), 'Server: seen'))
test('server check: unknown or null is not checked', () => {
  assert.equal(formatServerCheck({ server_check: 'unknown', server_confidence: 0.4 }), 'Server: not checked')
  assert.equal(formatServerCheck({ server_check: null }), 'Server: not checked')
})
test('server check: nothing for no check or a server event', () => {
  assert.equal(formatServerCheck({}), '')
  assert.equal(formatServerCheck(undefined), '')
  assert.equal(formatServerCheck({ source: 'server', server_check: 'seen' }), '')
})
test('pct', () => { assert.equal(pct(0.5), '50%'); assert.equal(pct(undefined), ''); assert.equal(pct(NaN), '') })
test('event label: new kinds, still face, unknown kind', () => {
  assert.equal(eventLabel({ kind: 'face_absent' }), 'Face not visible')
  assert.equal(eventLabel({ kind: 'multiple_faces', details: { static: true } }), 'Still face (picture?)')
  assert.equal(eventLabel({ kind: 'multiple_faces', details: {} }), 'Another face')
  assert.equal(eventLabel({ kind: 'brand_new' }), 'brand_new')
})
test('split: uncounted go to information', () => {
  const evs = [{ id: 1, counted: true }, { id: 2, counted: false }, { id: 3, counted: true }]
  const { main, info } = splitEvents(evs)
  assert.deepEqual(main.map((e) => e.id), [1, 3])
  assert.deepEqual(info.map((e) => e.id), [2])
  assert.deepEqual(splitEvents(undefined), { main: [], info: [] })
})
test('not checked in plain words', () => {
  assert.equal(notCheckedText(['server_video', 'server_voice']), 'server video check, other-voice check (off)')
  assert.equal(notCheckedText(['some_new_thing']), 'some new thing')
  assert.equal(notCheckedText(undefined), '')
})
