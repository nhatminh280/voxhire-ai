import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { classifyClipboard, classifyKey, createDebouncer } from './keyShortcuts.js'

const key = (k, mods = {}) => ({ key: k, code: mods.code ?? (k.length === 1 ? `Key${k.toUpperCase()}` : k),
  ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, ...mods })

describe('key shortcuts', () => {
  it('flags the developer tools keys on Windows / Linux and Mac', () => {
    assert.equal(classifyKey(key('F12')).id, 'devtools')
    assert.equal(classifyKey(key('I', { ctrlKey: true, shiftKey: true })).label,
      'developer tools (Ctrl+Shift+I)')
    assert.equal(classifyKey(key('j', { metaKey: true, shiftKey: true })).label,
      'developer tools (Cmd+Shift+J)')
    // Option+I types "ˆ" on a Mac: the physical key decides
    assert.equal(classifyKey(key('ˆ', { code: 'KeyI', metaKey: true, altKey: true })).label,
      'developer tools (Cmd+Option+I)')
    assert.equal(classifyKey(key('C', { ctrlKey: true, shiftKey: true })).id, 'devtools')
  })

  it('flags PrintScreen and nothing else', () => {
    assert.equal(classifyKey(key('PrintScreen')).id, 'screenshot')
    for (const e of [key('c', { ctrlKey: true }), key('v', { metaKey: true }), key('I'),
      key('Tab', { shiftKey: true }), key('K', { ctrlKey: true, shiftKey: true }), key('F5'), null]) {
      assert.equal(classifyKey(e), null)
    }
  })

  it('flags copy / cut / paste outside an editor only', () => {
    assert.deepEqual(classifyClipboard('paste', false), { id: 'paste', label: 'paste outside the editor' })
    assert.equal(classifyClipboard('copy', true), null)
    assert.equal(classifyClipboard('selectionchange', false), null)
  })

  it('reports one shortcut once per 2 s, others independently', () => {
    const due = createDebouncer(2000)
    assert.equal(due('devtools', 1000), true)
    assert.equal(due('devtools', 2500), false) // keyup of the same press / a held key
    assert.equal(due('paste', 2600), true)
    assert.equal(due('devtools', 3000), true)
  })
})
