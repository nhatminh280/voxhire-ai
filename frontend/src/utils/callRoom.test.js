import test from 'node:test'
import assert from 'node:assert/strict'
import {
  applyViolation,
  eventLabel,
  clockTime,
  feedFromEvents,
  initialFeed,
  kindLabel,
  problemOf,
  roomCommand,
  splitTiles,
} from './callRoom.js'

const IV = 'iv-1a2b3c4d'
const CAND = 'candidate-0b6f'

test('the interviewer drives the mode and the shown problem', () => {
  assert.deepEqual(roomCommand({ type: 'ui:mode', mode: 'coding' }, IV), { mode: 'coding' })
  assert.deepEqual(roomCommand({ type: 'ui:mode', mode: 'qa' }, 'hr-x'), { mode: 'qa' })
  assert.equal(roomCommand({ type: 'ui:mode', mode: 'whiteboard' }, IV), null)
  const problem = { id: 'p@1', title: 'Two sum', statement: '**Find** it', tests: ['hidden'] }
  assert.deepEqual(roomCommand({ type: 'ui:problem', problem }, IV), {
    problem: { id: 'p@1', title: 'Two sum', statement: '**Find** it' },
  })
  assert.deepEqual(roomCommand({ type: 'ui:problem', problem: null }, IV), { problem: null })
  assert.equal(roomCommand({ type: 'ui:problem', problem: { title: 'no id' } }, IV), null)
})

test('a candidate browser drives nobody and only the server ends the call', () => {
  assert.equal(roomCommand({ type: 'ui:mode', mode: 'coding' }, CAND), null)
  assert.equal(roomCommand({ type: 'ui:mode', mode: 'coding' }, null), null)
  assert.deepEqual(roomCommand({ type: 'control:end' }, null), { end: true })
  assert.equal(roomCommand({ type: 'control:end' }, IV), null)
  assert.equal(roomCommand({ type: 'control:end' }, CAND), null)
  const v = { type: 'proctor:violation', kind: 'tab_switch' }
  assert.deepEqual(roomCommand(v, null), { violation: v })
  assert.equal(roomCommand(v, CAND), null)
  assert.equal(roomCommand('junk', IV), null)
  assert.equal(roomCommand({ type: 'ui:agent_message' }, IV), null)
})

test('problemOf keeps only what the candidate may see', () => {
  assert.deepEqual(problemOf({ id: 'x@2', title: 7 }), { id: 'x@2', title: '', statement: '' })
  assert.equal(problemOf(null), null)
  assert.equal(problemOf({ id: '' }), null)
})

test('the integrity feed counts by kind, newest first, once per event id', () => {
  let feed = applyViolation(initialFeed, { kind: 'tab_switch', severity: 'medium', ts: 100 }, 999)
  feed = applyViolation(feed, { kind: 'gaze_away', started_at: 130, event_id: 'e1' }, 999)
  feed = applyViolation(feed, { kind: 'gaze_away', started_at: 130, event_id: 'e1' }, 999) // resent
  feed = applyViolation(feed, { kind: 'tab_switch' }, 200)
  feed = applyViolation(feed, { severity: 'high' }, 300) // no kind: ignored
  assert.equal(feed.total, 3)
  assert.deepEqual(feed.counts, { tab_switch: 2, gaze_away: 1 })
  assert.deepEqual(feed.events.map((e) => [e.kind, e.at]), [['tab_switch', 200], ['gaze_away', 130], ['tab_switch', 100]])
  assert.equal(feed.events[1].severity, 'medium')

  let long = initialFeed
  for (let i = 0; i < 60; i += 1) long = applyViolation(long, { kind: 'key_shortcut', ts: i + 1 }, 0)
  assert.equal(long.events.length, 50)
  assert.equal(long.total, 60)

  const ms = applyViolation(initialFeed, { kind: 'tab_switch', ts: 1_763_200_000_500 }, 0)
  assert.equal(ms.events[0].at, 1_763_200_000.5) // milliseconds read as seconds
})

test('a reloaded interviewer page starts from the integrity summary', () => {
  const feed = feedFromEvents([
    { id: 'b', kind: 'gaze_away', started_at: 200 },
    { id: 'a', kind: 'tab_switch', started_at: 100, severity: 'high' },
    { id: 'x' },
  ], 999)
  assert.deepEqual(feed.events.map((e) => e.id), ['b', 'a'])
  assert.deepEqual(feed.counts, { gaze_away: 1, tab_switch: 1 })
  // the live message for an event already listed is not counted twice
  assert.equal(applyViolation(feed, { kind: 'gaze_away', event_id: 'b' }, 999), feed)
  assert.deepEqual(feedFromEvents(undefined, 0), initialFeed)
})

test('labels, tiles and clock times', () => {
  assert.equal(kindLabel('phone_detected'), 'Phone in view')
  assert.equal(kindLabel('something_new'), 'something new')
  const people = [{ identity: IV }, { identity: CAND }, { identity: 'hr-1' }]
  const { candidate, others } = splitTiles(people)
  assert.equal(candidate.identity, CAND)
  assert.deepEqual(others.map((p) => p.identity), [IV, 'hr-1'])
  assert.equal(splitTiles([{ identity: IV }]).candidate, null)
  assert.match(clockTime(1_763_200_000), /^\d{2}:\d{2}:\d{2}$/)
})

test('the joining device list and unavailable checks are listed but not counted', () => {
  let feed = applyViolation(initialFeed, { kind: 'device_change', detail: 'initial: 1 camera, 1 mic', event_id: 'd0' }, 10)
  feed = applyViolation(feed, { kind: 'detection_unsupported', detail: 'usb', event_id: 'u0' }, 11)
  feed = applyViolation(feed, { kind: 'device_change', detail: 'added: USB mic', event_id: 'd1' }, 12)
  assert.equal(feed.events.length, 3)
  assert.equal(feed.total, 1)
  assert.deepEqual(feed.counts, { device_change: 1 })
  assert.equal(eventLabel(feed.events[2]), 'Devices at start')
  assert.equal(eventLabel(feed.events[0]), 'Device plugged in')
})
