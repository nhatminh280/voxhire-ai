import test from 'node:test'
import assert from 'node:assert/strict'
import {
  FrameAssembler,
  MAX_FRAME,
  MSG_FRAME,
  MSG_SYNC_REQUEST,
  NotepadSync,
  bindTextarea,
  diffText,
  toFrames,
  transformCursor,
} from './notepadSync.js'

// A room of peers over a fake LiveKit data channel: messages queue up and
// are delivered (in order per sender) when the test says so; a peer may be
// cut off, losing what is sent to and from it meanwhile.
function room() {
  const peers = new Map()
  const queue = []
  const offline = new Set()
  return {
    join(identity) {
      const sync = new NotepadSync({
        send: (bytes, to) => {
          if (offline.has(identity)) return
          queue.push({ from: identity, to, bytes: bytes.slice() })
        },
      })
      peers.set(identity, sync)
      return sync
    },
    cut(identity) { offline.add(identity) },
    heal(identity) { offline.delete(identity) },
    deliver() {
      let sent = 0
      while (queue.length) {
        const { from, to, bytes } = queue.shift()
        for (const [identity, sync] of peers) {
          if (identity === from || offline.has(identity)) continue
          if (to && to !== identity) continue
          sync.receive(bytes, from)
          sent += 1
        }
      }
      return sent
    },
    sent: () => queue.length,
  }
}

test('two peers converge under concurrent edits', () => {
  const net = room()
  const a = net.join('iv-1')
  const b = net.join('candidate-1')
  a.setText('def f():\n    pass\n')
  net.deliver()
  assert.equal(b.value, 'def f():\n    pass\n')

  // both type before either hears the other
  a.setText('def f(x):\n    pass\n')
  b.setText('def f():\n    return 1\n')
  net.deliver()
  assert.equal(a.value, b.value)
  assert.ok(a.value.includes('(x)') && a.value.includes('return 1'))
})

test('a late joiner gets the whole notepad from its sync request', () => {
  const net = room()
  const a = net.join('iv-1')
  a.setText('print("hello")')
  net.deliver()
  const late = net.join('candidate-1')
  late.requestSync()
  net.deliver()
  assert.equal(late.value, 'print("hello")')
  assert.equal(late.synced, true)
})

test('peers that both edited while cut off converge after one sync request', () => {
  const net = room()
  const a = net.join('iv-1')
  const b = net.join('candidate-1')
  a.setText('start')
  net.deliver()

  net.cut('candidate-1')
  a.setText('start + interviewer')
  b.setText('candidate + start')
  net.deliver() // lost both ways
  net.heal('candidate-1')
  assert.notEqual(a.value, b.value)

  b.requestSync() // the reconnect: b asks, a answers and asks back
  net.deliver()
  assert.equal(a.value, b.value)
  assert.ok(a.value.includes('interviewer') && a.value.includes('candidate'))
})

test('a notepad bigger than one data packet travels in frames', () => {
  const net = room()
  const a = net.join('iv-1')
  const big = 'x = 1  # a long line of code\n'.repeat(2000) // ~58 KB
  a.setText(big)
  const late = net.join('candidate-1')
  late.requestSync()
  net.deliver()
  assert.equal(late.value, big)
})

test('frames reassemble per sender, in any order, and a stray frame is ignored', () => {
  const msg = new Uint8Array(30_000).map((_, i) => i % 251)
  const frames = toFrames(msg, 7)
  assert.ok(frames.length === 3 && frames.every((f) => f.length <= MAX_FRAME && f[0] === MSG_FRAME))
  assert.deepEqual(toFrames(msg.subarray(0, 100), 8), [msg.subarray(0, 100)])

  const asm = new FrameAssembler()
  assert.equal(asm.push('a', frames[2]), null)
  assert.equal(asm.push('b', frames[0]), null) // another sender, same id: kept apart
  assert.equal(asm.push('a', frames[0]), null)
  assert.equal(asm.push('a', frames[0]), null) // a duplicate changes nothing
  assert.deepEqual(asm.push('a', frames[1]), msg)
  assert.equal(asm.push('a', new Uint8Array([MSG_FRAME, 1])), null)
})

test('a malformed message is dropped without breaking the notepad', () => {
  const net = room()
  const a = net.join('iv-1')
  a.setText('ok')
  const warn = console.warn
  console.warn = () => {}
  try {
    a.receive(new Uint8Array([2, 255, 255, 255]), 'candidate-1')
    a.receive(new Uint8Array([]), 'candidate-1')
    a.receive(new Uint8Array([9, 1, 2]), 'candidate-1')
  } finally {
    console.warn = warn
  }
  assert.equal(a.value, 'ok')
})

test('a sync request is answered to its sender only', () => {
  const sent = []
  const a = new NotepadSync({ send: (bytes, to) => sent.push({ type: bytes[0], to }) })
  a.setText('hi')
  sent.length = 0
  const b = new NotepadSync()
  a.receive(new Uint8Array([MSG_SYNC_REQUEST, ...encodeVector(b)]), 'candidate-1')
  assert.deepEqual(sent, [{ type: 1, to: 'candidate-1' }])
})

function encodeVector(sync) {
  // what requestSync() would send, minus the type byte
  const out = []
  const s = new NotepadSync({ doc: sync.doc, send: (bytes) => out.push(bytes) })
  s.requestSync()
  s.destroy()
  return out[0].subarray(1)
}

test('seedIfEmpty only fills an empty notepad', () => {
  const net = room()
  const a = net.join('iv-1')
  const b = net.join('candidate-1')
  assert.equal(a.seedIfEmpty('def solve():\n    pass\n'), true)
  assert.equal(a.seedIfEmpty('other'), false)
  net.deliver()
  assert.equal(b.value, 'def solve():\n    pass\n')
})

// ---------- the diff and the caret ----------

test('diffText finds the one changed range', () => {
  assert.deepEqual(diffText('hello world', 'hello brave world'), { index: 6, remove: 0, insert: 'brave ' })
  assert.deepEqual(diffText('hello world', 'hello'), { index: 5, remove: 6, insert: '' })
  assert.deepEqual(diffText('abc', 'aXc'), { index: 1, remove: 1, insert: 'X' })
  assert.deepEqual(diffText('', 'new'), { index: 0, remove: 0, insert: 'new' })
  assert.deepEqual(diffText('same', 'same'), { index: 4, remove: 0, insert: '' })
  // repeated letters: the edit is placed after the common prefix
  assert.deepEqual(diffText('aaa', 'aaaa'), { index: 3, remove: 0, insert: 'a' })
})

test('diffText never splits an emoji', () => {
  const d = diffText('a😀b', 'a😁b')
  assert.deepEqual(d, { index: 1, remove: 2, insert: '😁' })
  const apply = (s, { index, remove, insert }) => s.slice(0, index) + insert + s.slice(index + remove)
  for (const [from, to] of [['😀😀', '😀😁😀'], ['x😀', 'x'], ['😀x', 'x'], ['ab', 'a😀b']]) {
    assert.equal(apply(from, diffText(from, to)), to)
  }
})

test('the caret follows remote inserts and deletes', () => {
  // "abcdef", caret at 4 (between d and e)
  assert.equal(transformCursor(4, [{ retain: 1 }, { insert: 'XY' }]), 6)
  assert.equal(transformCursor(4, [{ retain: 1 }, { delete: 2 }]), 2)
  assert.equal(transformCursor(4, [{ retain: 3 }, { delete: 2 }]), 3)
  assert.equal(transformCursor(4, [{ retain: 5 }, { insert: 'Z' }]), 4)
  assert.equal(transformCursor(4, [{ retain: 4 }, { insert: 'Z' }]), 4)
  assert.equal(transformCursor(4, [{ insert: '>>' }]), 6)
})

// ---------- the textarea binding ----------

function fakeTextarea() {
  const listeners = {}
  const el = {
    value: '',
    selectionStart: 0,
    selectionEnd: 0,
    ownerDocument: { activeElement: null },
    setSelectionRange(start, end) {
      el.selectionStart = start
      el.selectionEnd = end
    },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn) },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn) },
    fire(type) { (listeners[type] || []).forEach((fn) => fn({ type })) },
    // the user types `text` at the caret
    type(text) {
      const at = el.selectionStart
      el.value = el.value.slice(0, at) + text + el.value.slice(el.selectionEnd)
      el.setSelectionRange(at + text.length, at + text.length)
      el.fire('input')
    },
  }
  el.ownerDocument.activeElement = el
  return el
}

test('the textarea and the notepad stay in step, caret included', () => {
  const net = room()
  const a = net.join('iv-1')
  const b = net.join('candidate-1')
  const el = fakeTextarea()
  const changes = []
  const unbind = bindTextarea(b, el, { onLocalChange: (v) => changes.push(v) })

  a.setText('return x')
  net.deliver()
  assert.equal(el.value, 'return x')

  el.setSelectionRange(7, 7) // before "x"
  el.type('2*')
  net.deliver()
  assert.equal(a.value, 'return 2*x')
  assert.deepEqual(changes, ['return 2*x'])

  a.setText('# note\nreturn 2*x') // the interviewer adds a line above
  net.deliver()
  assert.equal(el.value, '# note\nreturn 2*x')
  assert.equal(el.selectionStart, 16) // still before "x"

  unbind()
  a.setText('changed')
  net.deliver()
  assert.equal(el.value, '# note\nreturn 2*x')
})

test('remote changes wait for an IME composition to end', () => {
  const net = room()
  const a = net.join('iv-1')
  const b = net.join('candidate-1')
  const el = fakeTextarea()
  bindTextarea(b, el)
  a.setText('ab')
  net.deliver()

  el.setSelectionRange(2, 2)
  el.fire('compositionstart')
  el.value = 'abơ' // mid-composition (Vietnamese)
  el.setSelectionRange(3, 3)
  el.fire('input') // Chrome fires input while composing: not sent yet
  a.setText('Xab')
  net.deliver()
  assert.equal(el.value, 'abơ') // untouched while composing
  assert.equal(a.value, 'Xab')

  el.value = 'abờ'
  el.fire('compositionend')
  net.deliver()
  assert.equal(el.value, 'Xabờ')
  assert.equal(el.selectionStart, 4)
  assert.equal(a.value, 'Xabờ')

  el.fire('input') // Firefox's input after compositionend: nothing left to send
  net.deliver()
  assert.equal(a.value, 'Xabờ')
})

test('a seeded starter code shows in a bound textarea', () => {
  const net = room()
  const a = net.join('iv-1')
  const el = fakeTextarea()
  bindTextarea(a, el)
  a.seedIfEmpty('def solve(nums):\n    pass\n')
  assert.equal(el.value, 'def solve(nums):\n    pass\n')
})
