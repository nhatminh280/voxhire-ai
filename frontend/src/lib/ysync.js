// Yjs over the LiveKit data channel: binary updates (reliable), sync request / answer on connect
// and on new participants, frames for messages > 14 KB. One Y.Doc per `docKey` (e.g. a station id).
import { useEffect, useRef, useState } from 'react'
import { RoomEvent } from 'livekit-client'
import * as Y from 'yjs'

const T_UPDATE = 0, T_SYNC_REQ = 1, T_SYNC_RES = 2, T_FRAME = 3
const MAX = 14_000
const te = new TextEncoder()
const td = new TextDecoder()

function pack(type, key, payload = new Uint8Array()) {
  const s = te.encode(key)
  const out = new Uint8Array(2 + s.length + payload.length)
  out[0] = type; out[1] = s.length; out.set(s, 2); out.set(payload, 2 + s.length)
  return out
}
const unpack = (b) => ({ type: b[0], key: td.decode(b.subarray(2, 2 + b[1])), payload: b.subarray(2 + b[1]) })

/** Seed with a fixed client id: two peers seeding the same content produce the same Yjs items (no doubling). */
export function seedDoc(doc, fill) {
  const tmp = new Y.Doc()
  tmp.clientID = 1
  fill(tmp)
  Y.applyUpdate(doc, Y.encodeStateAsUpdate(tmp))
  tmp.destroy()
}

/**
 * room, topic, docKey; seed(doc) runs at once when this client owns the content (e.g. opened the station);
 * fallback(doc) runs when nobody answered the sync request within 2.5 s (everyone reloaded).
 * → { doc, synced, version }
 */
export function useYSync({ room, topic, docKey, seed, fallback }) {
  const [state, setState] = useState({ doc: null, key: null, n: 0 })
  const [synced, setSynced] = useState(false)
  const st = useRef({ pending: {} })
  const cb = useRef({})
  cb.current = { seed, fallback }

  const sendRaw = (bytes, to) => {
    if (!room || room.state !== 'connected') return
    const opts = { reliable: true, topic, destinationIdentities: to }
    if (bytes.length <= MAX) { room.localParticipant.publishData(bytes, opts).catch(() => {}); return }
    const id = (Math.random() * 2 ** 32) >>> 0
    const total = Math.ceil(bytes.length / MAX)
    for (let i = 0; i < total; i++) {
      const part = bytes.subarray(i * MAX, (i + 1) * MAX)
      const f = new Uint8Array(9 + part.length)
      const dv = new DataView(f.buffer)
      f[0] = T_FRAME; dv.setUint32(1, id); dv.setUint16(5, i); dv.setUint16(7, total)
      f.set(part, 9)
      room.localParticipant.publishData(f, opts).catch(() => {})
    }
  }

  useEffect(() => {
    if (!docKey || !room) return
    const d = new Y.Doc()
    const s = st.current
    s.doc = d; s.key = docKey; s.hasState = false
    setSynced(false)
    if (cb.current.seed) { cb.current.seed(d); s.hasState = true; setSynced(true) }
    d.on('update', (u, origin) => {
      if (origin === 'remote') return
      s.hasState = true
      sendRaw(pack(T_UPDATE, docKey, u))
    })
    const pend = s.pending[docKey]
    if (pend) { pend.forEach((u) => Y.applyUpdate(d, u, 'remote')); s.hasState = true; setSynced(true); delete s.pending[docKey] }
    setState((x) => ({ doc: d, key: docKey, n: x.n + 1 }))
    sendRaw(pack(T_SYNC_REQ, docKey))
    const t = setTimeout(async () => {
      if (s.hasState || s.key !== docKey) return
      await cb.current.fallback?.(d)
      setSynced(true)
    }, 2500)
    return () => { clearTimeout(t); setTimeout(() => d.destroy(), 0); if (s.key === docKey) { s.key = null; s.doc = null } }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docKey, room])

  useEffect(() => {
    if (!room) return
    const s = st.current
    const frames = new Map()
    const handle = (buf, from) => {
      const { type, key, payload } = unpack(buf)
      if (key !== s.key || !s.doc) {
        if (type !== T_SYNC_REQ) (s.pending[key] ??= []).push(payload.slice())
        return
      }
      if (type === T_SYNC_REQ) { if (s.hasState) sendRaw(pack(T_SYNC_RES, key, Y.encodeStateAsUpdate(s.doc)), [from]); return }
      Y.applyUpdate(s.doc, payload, 'remote')
      s.hasState = true
      setSynced(true)
    }
    const onData = (payload, participant, _kind, t) => {
      if (t !== topic) return
      const from = participant?.identity
      if (payload[0] !== T_FRAME) return handle(payload, from)
      const dv = new DataView(payload.buffer, payload.byteOffset)
      const k = `${from}:${dv.getUint32(1)}`
      const i = dv.getUint16(5), total = dv.getUint16(7)
      const f = frames.get(k) || { parts: new Array(total), got: 0 }
      if (!f.parts[i]) { f.parts[i] = payload.slice(9); f.got++ }
      frames.set(k, f)
      if (f.got < total) return
      frames.delete(k)
      const all = new Uint8Array(f.parts.reduce((n, p) => n + p.length, 0))
      let o = 0
      for (const p of f.parts) { all.set(p, o); o += p.length }
      handle(all, from)
    }
    const onJoin = (p) => { if (s.hasState && s.doc) sendRaw(pack(T_SYNC_RES, s.key, Y.encodeStateAsUpdate(s.doc)), [p.identity]) }
    room.on(RoomEvent.DataReceived, onData)
    room.on(RoomEvent.ParticipantConnected, onJoin)
    return () => { room.off(RoomEvent.DataReceived, onData); room.off(RoomEvent.ParticipantConnected, onJoin) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [room, topic])

  return { doc: state.key === docKey ? state.doc : null, version: state.n, synced, hasState: () => !!st.current.hasState }
}
