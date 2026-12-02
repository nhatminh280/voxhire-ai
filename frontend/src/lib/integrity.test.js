import { test } from 'node:test'
import assert from 'node:assert/strict'
import { eventLabel, flagTitle, screenCheckable, formatServerCheck, infoReason, isServerEvent, isStale, notCheckedLabel, notCheckedText, openForPrint, pct, pillTone, splitEvents } from './integrity.js'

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
test('server check: seen, but only a still picture (poster)', () => {
  assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: 0.5, server_static: true }), 'Server: seen, likely a picture (confidence 50%)')
  assert.equal(formatServerCheck({ server_check: 'not_seen', server_confidence: 0.8, server_static: true }), 'Server: not seen (confidence 80%)')
})
test('not checked: every token the backend sends has its words', () => {
  const want = {
    server_video: 'server video check',
    server_audio: 'server audio check',
    server_voice: 'other-voice check (off)',
    server_voice_enrol: 'other-voice check (no voice sample)',
    face: 'look-away check in the browser',
    window_management: 'second-screen check in the browser',
    usb: 'USB check in the browser',
    '?': 'a browser check',
  }
  for (const [token, words] of Object.entries(want)) assert.equal(notCheckedLabel(token), words, token)
  assert.equal(notCheckedText(['?']), 'a browser check')
})
test('isStale and isServerEvent', () => {
  assert.equal(isStale({ details: { stale: true } }), true)
  assert.equal(isStale({ details: {} }), false)
  assert.equal(isStale(undefined), false)
  assert.equal(isServerEvent({ details: { source: 'server' } }), true)
  assert.equal(isServerEvent({ details: { source: 'browser' } }), false)
  assert.equal(isServerEvent({}), false)
})
test('pill tone: stale rows look secondary', () => {
  assert.equal(pillTone({ counted: true, severity: 'high', details: {} }), 'danger')
  assert.equal(pillTone({ counted: true, severity: 'medium', details: {} }), 'human')
  assert.equal(pillTone({ counted: true, severity: 'low', details: {} }), 'dim')
  assert.equal(pillTone({ counted: false, severity: 'high', details: {} }), 'dim')
  assert.equal(pillTone({ counted: true, severity: 'high', details: { stale: true } }), 'dim')
})
test('why a server row is only listed', () => {
  assert.equal(infoReason({ counted: false, details: { source: 'server', duplicate_of: 'e1' } }), 'same moment as a browser event')
  assert.equal(infoReason({ counted: false, details: { source: 'server', provisional: true } }), 'provisional, not counted yet')
  assert.equal(infoReason({ counted: false, details: { source: 'server' } }), '')
  assert.equal(infoReason({ counted: true, details: { provisional: true } }), '')
})
test('print opens the closed groups and puts them back after', () => {
  const groups = [{ open: false }, { open: true }, { open: false }]
  const restore = openForPrint(groups)
  assert.deepEqual(groups.map((g) => g.open), [true, true, true])
  restore()
  assert.deepEqual(groups.map((g) => g.open), [false, true, false])
  openForPrint([])()
})

test('risk: labels and tones, never a cheating verdict', async () => {
  const { riskLabel, riskTone, coverageText, coverageLabel, findingTone } = await import('./integrity.js')
  assert.equal(riskLabel('insufficient'), 'Not enough data')
  assert.equal(riskLabel('high'), 'High')
  assert.equal(riskLabel('some_new'), 'some new')
  assert.equal(riskTone('high'), 'danger')
  assert.equal(riskTone('low'), 'ok')
  assert.equal(riskTone('insufficient'), 'dim')
  assert.equal(coverageLabel('focus'), 'tab switching')
  assert.equal(coverageLabel('server_audio'), 'server audio check')
  assert.equal(coverageText({ checked: ['face', 'focus'], not_checked: ['recording'] }), 'Checked: face / gaze, tab switching · Not checked: recording')
  assert.equal(coverageText({ checked: [], not_checked: [] }), '')
  assert.equal(coverageText(undefined), '')
  assert.equal(findingTone({ level: 'high' }), 'danger')
  assert.equal(findingTone({ level: 'medium' }), 'human')
  for (const l of ['low', 'medium', 'high', 'insufficient']) assert.doesNotMatch(riskLabel(l), /cheat|gian lận/i)
})

test('live alert: the tab title gets "(!) " once, and loses it again', () => {
  assert.equal(flagTitle('Room · Phase 3', true), '(!) Room · Phase 3')
  assert.equal(flagTitle('(!) Room · Phase 3', true), '(!) Room · Phase 3')
  assert.equal(flagTitle('(!) Room · Phase 3', false), 'Room · Phase 3')
  assert.equal(flagTitle('Room', false), 'Room')
  assert.equal(flagTitle(undefined, true), '(!) ')
})

test('second-screen check: only a browser with screen.isExtended (Chrome / Edge on a computer)', () => {
  assert.equal(screenCheckable({ isExtended: false }), true)
  assert.equal(screenCheckable({ isExtended: true }), true)
  assert.equal(screenCheckable({}), false) // Firefox, Safari
  assert.equal(screenCheckable(null), false)
})
