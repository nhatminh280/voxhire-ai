// The shared notepad of a human-led call (SOW-13 P9, §5.4): one Yjs text,
// synced between the browsers over the LiveKit data channel (topic
// "notepad", reliable). Pure — no "@/" imports — so node:test covers it.
//
// Wire format (binary, first byte = message type):
//   0  sync request: our state vector. Every peer replies (1) with what we
//      lack, and asks back (0) when OUR vector shows it lacks something —
//      so two peers that both edited while apart converge either way.
//   1  sync reply: a Yjs update (the diff against the requester's vector).
//   2  update: one local change, broadcast as it happens.
//   3  a frame of a bigger message (extension): [3, id u32, index u16,
//      count u16, ...bytes]. Messages over MAX_FRAME bytes (a big paste, the
//      first sync of a long notepad) are split, as LiveKit data packets
//      should stay small; the receiver reassembles them per sender.
// A late joiner (or a reconnect) sends a sync request.
import * as Y from 'yjs'

export const NOTEPAD_TOPIC = 'notepad'
export const MSG_SYNC_REQUEST = 0
export const MSG_SYNC_REPLY = 1
export const MSG_UPDATE = 2
export const MSG_FRAME = 3
export const MAX_FRAME = 12_000
const FRAME_HEADER = 9
const MAX_PARTIAL = 32

const REMOTE = Symbol('notepad-remote')

function message(type, payload) {
  const out = new Uint8Array(payload.length + 1)
  out[0] = type
  out.set(payload, 1)
  return out
}

// A message as it goes on the wire: itself, or frames of at most maxBytes.
export function toFrames(msg, id, maxBytes = MAX_FRAME) {
  if (msg.length <= maxBytes) return [msg]
  const size = maxBytes - FRAME_HEADER
  const count = Math.ceil(msg.length / size)
  const frames = []
  for (let index = 0; index < count; index += 1) {
    const part = msg.subarray(index * size, (index + 1) * size)
    const frame = new Uint8Array(FRAME_HEADER + part.length)
    const view = new DataView(frame.buffer)
    frame[0] = MSG_FRAME
    view.setUint32(1, id >>> 0)
    view.setUint16(5, index)
    view.setUint16(7, count)
    frame.set(part, FRAME_HEADER)
    frames.push(frame)
  }
  return frames
}

// Reassembles framed messages, per sender. push() → the whole message once
// its last frame arrived, else null.
export class FrameAssembler {
  constructor() {
    this.partial = new Map()
  }

  push(from, frame) {
    if (frame.length < FRAME_HEADER) return null
    const view = new DataView(frame.buffer, frame.byteOffset, frame.byteLength)
    const id = view.getUint32(1)
    const index = view.getUint16(5)
    const count = view.getUint16(7)
    const key = `${from}:${id}`
    let entry = this.partial.get(key)
    if (!entry) {
      entry = { parts: new Array(count), got: 0 }
      this.partial.set(key, entry)
      if (this.partial.size > MAX_PARTIAL) {
        this.partial.delete(this.partial.keys().next().value) // a sender that left mid-message
      }
    }
    if (index >= count || entry.parts.length !== count || entry.parts[index]) return null
    entry.parts[index] = frame.slice(FRAME_HEADER)
    entry.got += 1
    if (entry.got < count) return null
    this.partial.delete(key)
    const total = entry.parts.reduce((n, p) => n + p.length, 0)
    const whole = new Uint8Array(total)
    let at = 0
    for (const part of entry.parts) {
      whole.set(part, at)
      at += part.length
    }
    return whole
  }
}

function lacks(ourVector, theirVector) {
  for (const [client, clock] of theirVector) {
    if (clock > (ourVector.get(client) ?? 0)) return true
  }
  return false
}

// One browser's side of the notepad. `send(bytes, to)` is the transport:
// `to` = one participant identity, or undefined for everyone.
export class NotepadSync {
  constructor({ send, doc = new Y.Doc() } = {}) {
    this.doc = doc
    this.text = doc.getText('notepad')
    this.send = send
    this.localOrigin = this
    this.synced = false // a peer answered our sync request
    this.assembler = new FrameAssembler()
    this.nextId = Math.floor(Math.random() * 0xffffffff)
    this.onUpdate = (update, origin) => {
      if (origin !== REMOTE) this.transmit(message(MSG_UPDATE, update))
    }
    doc.on('update', this.onUpdate)
  }

  // The page wires the room's data channel in once it has one.
  setTransport(send) {
    this.send = send
  }

  transmit(msg, to) {
    if (!this.send) return
    this.nextId = (this.nextId + 1) >>> 0
    for (const frame of toFrames(msg, this.nextId)) {
      try {
        this.send(frame, to)
      } catch {
        // offline: the next sync request heals it
      }
    }
  }

  // Ask the room for what we lack (on join and on every reconnect).
  requestSync(to) {
    this.transmit(message(MSG_SYNC_REQUEST, Y.encodeStateVector(this.doc)), to)
  }

  receive(bytes, from) {
    const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes)
    if (!data.length) return
    if (data[0] === MSG_FRAME) {
      const whole = this.assembler.push(from, data)
      if (whole) this.receive(whole, from)
      return
    }
    const payload = data.subarray(1)
    try {
      if (data[0] === MSG_SYNC_REQUEST) {
        this.transmit(message(MSG_SYNC_REPLY, Y.encodeStateAsUpdate(this.doc, payload)), from)
        const ours = Y.decodeStateVector(Y.encodeStateVector(this.doc))
        if (lacks(ours, Y.decodeStateVector(payload))) this.requestSync(from)
      } else if (data[0] === MSG_SYNC_REPLY) {
        Y.applyUpdate(this.doc, payload, REMOTE)
        this.synced = true
      } else if (data[0] === MSG_UPDATE) {
        Y.applyUpdate(this.doc, payload, REMOTE)
      }
    } catch (err) {
      console.warn('[notepad] dropped a malformed message:', err)
    }
  }

  get value() {
    return this.text.toString()
  }

  // One local edit: replace `remove` characters at `index` by `insert`.
  applyChange({ index, remove, insert }) {
    const at = Math.min(Math.max(0, index), this.text.length)
    const cut = Math.min(Math.max(0, remove), this.text.length - at)
    if (!cut && !insert) return
    this.doc.transact(() => {
      if (cut) this.text.delete(at, cut)
      if (insert) this.text.insert(at, insert)
    }, this.localOrigin)
  }

  // Make the text equal `next` with the smallest edit (one local change).
  setText(next) {
    const current = this.text.toString()
    if (current !== next) this.applyChange(diffText(current, next))
  }

  // Put `text` in an empty notepad (the starter code, the saved text). Not
  // the binding's own origin: a bound textarea shows it at once.
  seedIfEmpty(text) {
    if (!text || this.text.length > 0) return false
    this.doc.transact(() => this.text.insert(0, text))
    return true
  }

  destroy() {
    this.doc.off('update', this.onUpdate)
    this.send = null
  }
}

const isHigh = (code) => code >= 0xd800 && code <= 0xdbff
const isLow = (code) => code >= 0xdc00 && code <= 0xdfff

// The one edit turning oldText into newText: the common prefix and suffix
// stay, the middle is replaced. Never splits a surrogate pair (an emoji).
export function diffText(oldText, newText) {
  let start = 0
  const shortest = Math.min(oldText.length, newText.length)
  while (start < shortest && oldText[start] === newText[start]) start += 1
  if (start > 0 && isHigh(oldText.charCodeAt(start - 1))) start -= 1
  let endOld = oldText.length
  let endNew = newText.length
  while (endOld > start && endNew > start && oldText[endOld - 1] === newText[endNew - 1]) {
    endOld -= 1
    endNew -= 1
  }
  if (endOld < oldText.length && isLow(oldText.charCodeAt(endOld))) {
    endOld += 1
    endNew += 1
  }
  return { index: start, remove: endOld - start, insert: newText.slice(start, endNew) }
}

// Where a caret at `pos` goes when a remote change (a Y.Text delta:
// retain / insert / delete ops) is applied. An insert exactly at the caret
// stays after it (the caret does not move).
export function transformCursor(pos, delta) {
  let at = 0
  let shift = 0
  for (const op of delta) {
    if (op.retain != null) {
      at += op.retain
    } else if (op.insert != null) {
      if (at < pos) shift += typeof op.insert === 'string' ? op.insert.length : 1
    } else if (op.delete != null) {
      if (at < pos) shift -= Math.min(op.delete, pos - at)
      at += op.delete
    }
  }
  return pos + shift
}

// Two-way binding of a <textarea> to the notepad. Local typing becomes the
// smallest Yjs edit against `base` (the notepad text the textarea shows);
// a remote change rewrites the value and keeps the caret and selection
// where they were in the text. An IME composition (Vietnamese, CJK) is
// never disturbed: while it runs, local input is not sent and remote
// changes are held back; at its end the composed edit is moved through
// the held-back changes and applied. Returns the unbind function.
export function bindTextarea(sync, el, { onLocalChange } = {}) {
  const text = sync.text
  let base = text.toString()
  let composing = false
  let held = [] // remote deltas the textarea has not shown yet
  el.value = base

  const focused = () => el.ownerDocument?.activeElement === el
  const pushLocal = () => {
    const change = diffText(base, el.value)
    if (held.length) {
      const move = (pos) => held.reduce((p, delta) => transformCursor(p, delta), pos)
      const start = move(change.index)
      const end = move(change.index + change.remove)
      held = []
      sync.applyChange({ index: start, remove: Math.max(0, end - start), insert: change.insert })
      el.value = text.toString()
      const caret = start + change.insert.length
      if (focused()) el.setSelectionRange(caret, caret)
    } else {
      sync.applyChange(change)
    }
    base = text.toString()
    if (change.remove || change.insert) onLocalChange?.(base)
  }
  const onInput = (event) => {
    if (composing || event?.isComposing) return
    pushLocal()
  }
  const onCompositionStart = () => {
    composing = true
  }
  const onCompositionEnd = () => {
    composing = false
    pushLocal()
  }
  const observer = (event, transaction) => {
    if (transaction.origin === sync.localOrigin) return
    if (composing) {
      held.push(event.delta)
      return
    }
    const [start, end] = [el.selectionStart, el.selectionEnd]
    el.value = text.toString()
    base = el.value
    if (focused()) {
      el.setSelectionRange(transformCursor(start, event.delta), transformCursor(end, event.delta))
    }
  }

  text.observe(observer)
  el.addEventListener('input', onInput)
  el.addEventListener('compositionstart', onCompositionStart)
  el.addEventListener('compositionend', onCompositionEnd)
  return () => {
    text.unobserve(observer)
    el.removeEventListener('input', onInput)
    el.removeEventListener('compositionstart', onCompositionStart)
    el.removeEventListener('compositionend', onCompositionEnd)
  }
}
