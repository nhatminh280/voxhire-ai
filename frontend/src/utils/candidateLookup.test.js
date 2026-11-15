import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  decisionLabel,
  hasMatches,
  isLookupEmail,
  isLookupPhone,
  isValidPhoneInput,
  kindLabel,
  lookupKey,
  lookupQuery,
  normalizeEmail,
  normalizePhone,
  queryOfKey,
  summarizeMatches,
} from './candidateLookup.js'

describe('candidateLookup', () => {
  it('normalises the email like the backend (lower, trimmed)', () => {
    assert.equal(normalizeEmail('  Ana.Tran@Example.COM '), 'ana.tran@example.com')
    assert.equal(normalizeEmail('   '), null)
    assert.equal(normalizeEmail(undefined), null)
  })

  it('normalises the phone like the backend (+84 → 0, digits only)', () => {
    assert.equal(normalizePhone('0912 345 678'), '0912345678')
    assert.equal(normalizePhone('+84 912-345-678'), '0912345678')
    assert.equal(normalizePhone('84912345678'), '0912345678')
    assert.equal(normalizePhone('+84 (0) 912 345 678'), '0912345678')
    assert.equal(normalizePhone('+1 650 555 1234'), '16505551234')
    assert.equal(normalizePhone('8491234'), '8491234')
    assert.equal(normalizePhone('call me'), null)
  })

  it('looks up only whole addresses and numbers', () => {
    assert.equal(isLookupEmail('ana@example.com'), true)
    for (const half of ['ana', 'ana@', 'ana@example', '', null]) assert.equal(isLookupEmail(half), false)
    assert.equal(isLookupPhone('+84 912 345 678'), true)
    for (const bad of ['0912', '1'.repeat(16), 'abc', '']) assert.equal(isLookupPhone(bad), false)
  })

  it('accepts an empty phone field but not a broken number', () => {
    assert.equal(isValidPhoneInput(''), true)
    assert.equal(isValidPhoneInput('  '), true)
    assert.equal(isValidPhoneInput('0912 345 678'), true)
    assert.equal(isValidPhoneInput('0912 34'), false)
  })

  it('keys a pair by what is worth looking up', () => {
    assert.deepEqual(lookupQuery(' ANA@example.com', '0912'), { email: 'ana@example.com', phone: null })
    assert.equal(lookupQuery('ana@', '12'), null)
    assert.equal(lookupKey('ana@', ''), null)
    assert.equal(lookupKey('Ana@Example.com', '+84912345678'), lookupKey('ana@example.com', '0912 345 678'))
    assert.notEqual(lookupKey('ana@example.com', ''), lookupKey('ana@example.com', '0912345678'))
    assert.deepEqual(queryOfKey(lookupKey('ana@example.com', '+84 912 345 678')),
      { email: 'ana@example.com', phone: '0912345678' })
  })

  it('sums the integrity events of every match, most frequent first', () => {
    const result = {
      flagged: true,
      matches: [
        { mine: true, integrity: { events: 3, kinds: { tab_switch: 2, gaze_away: 1 } } },
        { mine: false, integrity: { events: 2, kinds: { gaze_away: 2 } } },
        { mine: false, integrity: { events: 0, kinds: {} } },
      ],
    }
    const s = summarizeMatches(result)
    assert.deepEqual([s.total, s.mine, s.others, s.flagged, s.events], [3, 1, 2, true, 5])
    assert.deepEqual(s.kinds.map((k) => [k.kind, k.count]), [['gaze_away', 3], ['tab_switch', 2]])
    assert.equal(s.kinds[0].label, 'Looked away from the screen')
    assert.deepEqual(summarizeMatches(null), {
      total: 0, mine: 0, others: 0, flagged: false, events: 0, kinds: [] })
    assert.equal(hasMatches(result), true)
    assert.equal(hasMatches({ flagged: false, matches: [] }), false)
  })

  it('labels kinds and decisions', () => {
    assert.equal(kindLabel('phone_detected'), 'Phone in view')
    assert.equal(kindLabel('new_kind'), 'new kind')
    assert.equal(decisionLabel('reject'), 'Rejected')
    assert.equal(decisionLabel(null), null)
  })
})
