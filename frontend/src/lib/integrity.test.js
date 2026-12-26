import { test } from 'node:test'
import assert from 'node:assert/strict'
import { translate } from './i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'
import { KINDS } from './format.js'
import { COVERAGE_TOKENS, NOT_CHECKED_TOKENS, RISK_LEVELS, coverageLabel, coverageText, eventLabel, riskLabel, flagTitle, screenCheckable, formatServerCheck, infoReason, isServerEvent, isServerRejected, isStale, notCheckedLabel, notCheckedText, openForPrint, pct, pillTone, splitEvents } from './integrity.js'

const t = (k, v) => translate({ en, vi }, 'en', k, v)
const tvi = (k, v) => translate({ en, vi }, 'vi', k, v)

test('server check: seen with confidence', () => assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: 0.917 }, t), 'Server: seen (confidence 92%)'))
test('server check: not seen', () => assert.equal(formatServerCheck({ server_check: 'not_seen', server_confidence: 0.8 }, t), 'Server: not seen (confidence 80%)'))
test('server check: seen without confidence', () => assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: null }, t), 'Server: seen'))
test('server check: unknown or null is not checked', () => {
  assert.equal(formatServerCheck({ server_check: 'unknown', server_confidence: 0.4 }, t), 'Server: not checked')
  assert.equal(formatServerCheck({ server_check: null }, t), 'Server: not checked')
})
test('server check: nothing for no check or a server event', () => {
  assert.equal(formatServerCheck({}, t), '')
  assert.equal(formatServerCheck(undefined, t), '')
  assert.equal(formatServerCheck({ source: 'server', server_check: 'seen' }, t), '')
})
test('pct', () => { assert.equal(pct(0.5), '50%'); assert.equal(pct(undefined), ''); assert.equal(pct(NaN), '') })
test('event label: new kinds, still face, unknown kind', () => {
  assert.equal(eventLabel({ kind: 'face_absent' }, t), 'Face not visible')
  assert.equal(eventLabel({ kind: 'multiple_faces', details: { static: true } }, t), 'Still face (picture?)')
  assert.equal(eventLabel({ kind: 'multiple_faces', details: {} }, t), 'Another face')
  assert.equal(eventLabel({ kind: 'brand_new' }, t), 'brand_new')
})
test('split: uncounted go to information', () => {
  const evs = [{ id: 1, counted: true }, { id: 2, counted: false }, { id: 3, counted: true }]
  const { main, info } = splitEvents(evs)
  assert.deepEqual(main.map((e) => e.id), [1, 3])
  assert.deepEqual(info.map((e) => e.id), [2])
  assert.deepEqual(splitEvents(undefined), { main: [], info: [], rejected: [] })
})
test('not checked in plain words', () => {
  assert.equal(notCheckedText(['server_video', 'server_voice'], t), 'server video check, other-voice check (off)')
  assert.equal(notCheckedText(['some_new_thing'], t), 'some new thing')
  assert.equal(notCheckedText(undefined, t), '')
})
test('server check: seen, but only a still picture (poster)', () => {
  assert.equal(formatServerCheck({ server_check: 'seen', server_confidence: 0.5, server_static: true }, t), 'Server: seen, likely a picture (confidence 50%)')
  assert.equal(formatServerCheck({ server_check: 'not_seen', server_confidence: 0.8, server_static: true }, t), 'Server: not seen (confidence 80%)')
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
  for (const [token, words] of Object.entries(want)) assert.equal(notCheckedLabel(token, t), words, token)
  assert.equal(notCheckedText(['?'], t), 'a browser check')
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
  assert.equal(infoReason({ counted: false, details: { source: 'server', duplicate_of: 'e1' } }, t), 'same moment as a browser event')
  assert.equal(infoReason({ counted: false, details: { source: 'server', provisional: true } }, t), 'provisional, not counted yet')
  assert.equal(infoReason({ counted: false, details: { source: 'server' } }, t), '')
  assert.equal(infoReason({ kind: 'gaze_away', counted: false, details: { reason: 'eyes' } }, t), 'eyes only, head in view')
  assert.equal(infoReason({ kind: 'gaze_away', counted: false, details: { reason: 'eyes' } }, tvi), 'chỉ do mắt, đầu vẫn trong khung')
  assert.equal(infoReason({ kind: 'gaze_away', counted: false, details: { reason: 'head_turned' } }, t), '')
  assert.equal(infoReason({ kind: 'gaze_away', counted: true, details: { reason: 'eyes' } }, t), '')
  assert.equal(infoReason({ counted: true, details: { provisional: true } }, t), '')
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
  const { riskTone, findingTone } = await import('./integrity.js')
  assert.equal(riskLabel('insufficient', t), 'Not enough data')
  assert.equal(riskLabel('high', t), 'High')
  assert.equal(riskLabel('some_new', t), 'some new')
  assert.equal(riskTone('high'), 'danger')
  assert.equal(riskTone('low'), 'ok')
  assert.equal(riskTone('insufficient'), 'dim')
  assert.equal(coverageLabel('focus', t), 'tab switching')
  assert.equal(coverageLabel('server_audio', t), 'server audio check')
  assert.equal(coverageText({ checked: ['face', 'focus'], not_checked: ['recording'] }, t), 'Checked: face / gaze, tab switching · Not checked: recording')
  assert.equal(coverageText({ checked: [], not_checked: [] }, t), '')
  assert.equal(coverageText(undefined, t), '')
  assert.equal(findingTone({ level: 'high' }), 'danger')
  assert.equal(findingTone({ level: 'medium' }), 'human')
  for (const l of ['low', 'medium', 'high', 'insufficient']) assert.doesNotMatch(riskLabel(l, t), /cheat|gian lận/i)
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

test('vi labels differ from en and never leak a raw key', () => {
  const rawKey = /\b(integrity|kind|report)\.\w+/
  const out = [
    eventLabel({ kind: 'face_absent' }, tvi), eventLabel({ kind: 'multiple_faces', details: { static: true } }, tvi),
    formatServerCheck({ server_check: 'seen', server_confidence: 0.917 }, tvi),
    formatServerCheck({ server_check: 'seen', server_confidence: 0.5, server_static: true }, tvi),
    infoReason({ counted: false, details: { duplicate_of: 'e1' } }, tvi), infoReason({ counted: false, details: { provisional: true } }, tvi), infoReason({ kind: 'gaze_away', counted: false, details: { reason: 'eyes' } }, tvi),
    notCheckedText(['server_video', '?'], tvi), coverageText({ checked: ['face'], not_checked: ['recording'] }, tvi),
  ]
  assert.notEqual(out[0], eventLabel({ kind: 'face_absent' }, t))
  assert.notEqual(out[2], 'Server: seen (confidence 92%)')
  assert.match(out[2], /92%/)
  for (const x of out) { assert.ok(x); assert.doesNotMatch(x, rawKey) }
  for (const l of RISK_LEVELS) { assert.notEqual(riskLabel(l, tvi), riskLabel(l, t), l); assert.doesNotMatch(riskLabel(l, tvi), rawKey) }
})

test('every kind, risk level, not-checked token and coverage token has words in both languages', () => {
  for (const k of KINDS) {
    assert.notEqual(eventLabel({ kind: k }, t), k, k)
    assert.notEqual(eventLabel({ kind: k }, tvi), eventLabel({ kind: k }, t), k)
  }
  for (const k of NOT_CHECKED_TOKENS) assert.notEqual(notCheckedLabel(k, tvi), notCheckedLabel(k, t), k)
  for (const k of COVERAGE_TOKENS) assert.notEqual(coverageLabel(k, tvi), coverageLabel(k, t), k)
})

const rej = (kind, details, extra = {}) => ({ kind, counted: true, severity: 'medium', details, ...extra })
test('server rejected: same rule as the backend (look-away or extra face not seen, still picture)', () => {
  assert.equal(isServerRejected(rej('gaze_away', { server_check: 'not_seen', server_confidence: 0.8 })), true)
  assert.equal(isServerRejected(rej('multiple_faces', { server_check: 'not_seen' })), true)
  assert.equal(isServerRejected(rej('multiple_faces', { server_static: true, server_check: 'seen' })), true)
  assert.equal(isServerRejected(rej('gaze_away', { server_check: 'seen' })), false)
  assert.equal(isServerRejected(rej('gaze_away', { server_static: true })), false)  // a still picture only matters for another face
  assert.equal(isServerRejected(rej('tab_hidden', { server_check: 'not_seen' })), false)  // only the server-checked kinds
  assert.equal(isServerRejected(rej('gaze_away', {})), false)
  assert.equal(isServerRejected(rej('gaze_away', { source: 'server', server_check: 'not_seen' })), false)  // an Orchestrator checkpoint
  assert.equal(isServerRejected(undefined), false)
  assert.equal(isServerRejected({ kind: 'gaze_away' }), false)
})
test('split: rows the server did not see leave the counted list, keep their order and review state', () => {
  const evs = [
    rej('gaze_away', { server_check: 'seen' }, { id: 1 }),
    rej('gaze_away', { server_check: 'not_seen' }, { id: 2, review_status: 'confirmed' }),
    { id: 3, kind: 'gaze_away', counted: false, details: { server_check: 'not_seen' } },  // uncounted stays "listed, not counted"
    rej('multiple_faces', { server_static: true }, { id: 4 }),
    rej('tab_hidden', {}, { id: 5 }),
  ]
  const { main, info, rejected } = splitEvents(evs)
  assert.deepEqual(main.map((e) => e.id), [1, 5])
  assert.deepEqual(rejected.map((e) => e.id), [2, 4])
  assert.deepEqual(info.map((e) => e.id), [3])
  assert.equal(rejected[0].review_status, 'confirmed')  // the same row objects, so Confirm/Dismiss/jump/frames work as before
})
test('pill tone: a server-rejected row looks secondary, a seen one keeps its severity', () => {
  assert.equal(pillTone(rej('gaze_away', { server_check: 'not_seen' }, { severity: 'high' })), 'dim')
  assert.equal(pillTone(rej('gaze_away', { server_check: 'seen' }, { severity: 'high' })), 'danger')
})
test('the "for information (not confirmed by the server)" heading, EN and VI', () => {
  assert.equal(t('report.forInformationRejected', { n: 3 }), 'For information (not confirmed by the server) · 3')
  assert.equal(tvi('report.forInformationRejected', { n: 3 }), 'Chỉ để tham khảo (server không xác nhận) · 3')
})
