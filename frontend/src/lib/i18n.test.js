import test from 'node:test'
import assert from 'node:assert/strict'
import { candidateLang, flatKeys, hasKey, humanize, normLang, translate } from './i18n.js'
import { errText } from './api.js'
import { fmtHM, fmtTime } from './format.js'

const dicts = {
  en: {
    a: { b: 'Hello', name: 'Hi {name}', items: { one: '1 item', other: '{n} items' }, fn: (v) => `fn:${v.x}` },
    errors: { room_full: 'Room is full' },
    onlyEn: 'English only',
  },
  vi: { a: { b: 'Xin chào' } },
}

test('normLang', () => {
  assert.equal(normLang('vi-VN'), 'vi')
  assert.equal(normLang('VI'), 'vi')
  assert.equal(normLang('en-US'), 'en')
  assert.equal(normLang(undefined), 'en')
})

test('translate nested, fallback to en, humanized unknown key', () => {
  assert.equal(translate(dicts, 'vi', 'a.b'), 'Xin chào')
  assert.equal(translate(dicts, 'vi', 'onlyEn'), 'English only')
  const missing = translate(dicts, 'vi', 'errors.link_revoked')
  assert.equal(missing, 'link revoked')
  assert.ok(!missing.includes('errors.'))
  assert.equal(humanize('link_revoked'), 'link revoked')
})

test('translate interpolation, plural, function', () => {
  assert.equal(translate(dicts, 'en', 'a.name', { name: 'Lan' }), 'Hi Lan')
  assert.equal(translate(dicts, 'en', 'a.items', { n: 1 }), '1 item')
  assert.equal(translate(dicts, 'en', 'a.items', { n: 3 }), '3 items')
  assert.equal(translate(dicts, 'en', 'a.fn', { x: 7 }), 'fn:7')
})

test('hasKey and flatKeys', () => {
  assert.ok(hasKey(dicts, 'en', 'a.items'))
  assert.ok(!hasKey(dicts, 'vi', 'onlyEn'))
  assert.deepEqual(flatKeys(dicts.en).sort(), ['a.b', 'a.fn', 'a.items', 'a.name', 'errors.room_full', 'onlyEn'])
})

test('errText unknown code and known code', () => {
  const t = (k, v) => translate(dicts, 'en', k, v)
  assert.equal(errText({ detail: 'some_new_code' }, t), 'some new code')
  assert.equal(errText({ detail: 'room_full' }, t), 'Room is full')
  assert.equal(errText({ detail: 'room_full' }), 'room full')
  assert.equal(errText({ detail: [{ loc: ['body', 'email'], msg: 'bad' }] }, t), 'email: bad')
})

test('fmtHM and fmtTime by locale', () => {
  const iso = '2026-12-08T07:05:00Z'
  assert.equal(fmtHM(iso, 'vi'), '14:05')
  assert.equal(fmtHM(iso, 'en'), '14:05')
  assert.notEqual(fmtTime(iso, 'vi'), fmtTime(iso, 'en'))
  assert.equal(fmtTime(null), '—')
})

test('candidateLang: override, then case language, then the browser', () => {
  assert.equal(candidateLang({ caseLang: 'vi', override: null }), 'vi')
  assert.equal(candidateLang({ caseLang: 'vi', override: 'en' }), 'en')
  assert.equal(candidateLang({ caseLang: 'en', override: 'vi', browser: 'en-US' }), 'vi')
  assert.equal(candidateLang({ caseLang: undefined, override: null, browser: 'en-US' }), 'en')
  assert.equal(candidateLang({ caseLang: undefined, override: null, browser: 'vi-VN' }), 'vi')
  assert.equal(candidateLang({}), 'en')
})
