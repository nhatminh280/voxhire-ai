import { test } from 'node:test'
import assert from 'node:assert/strict'
import { errorText } from './errorText.js'

test('an Error gives its message, a string itself', () => {
  assert.equal(errorText(new Error('wasm fetch failed')), 'wasm fetch failed')
  assert.equal(errorText('denied'), 'denied')
})

test('a DOM event gives its type (and what failed to load), never [object Event]', () => {
  assert.equal(errorText({ type: 'error' }), 'error event')
  assert.equal(errorText({ type: 'error', target: { src: 'https://cdn.example/npm/v/x.wasm?v=1' } }),
    'error loading x.wasm')
  assert.equal(errorText({ toString: () => '[object Event]' }), 'unknown error')
  assert.equal(errorText(undefined), 'unknown error')
})
