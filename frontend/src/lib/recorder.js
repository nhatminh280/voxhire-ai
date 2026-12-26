// Recording parts (SOW-04 §7): one part per recorder start, a 10 s chunk each, last chunk on pagehide. When the backend
// stores recordings in a bucket it answers the new part with `upload`, and the chunks go straight to the bucket in
// fixed-size parts (bucketUploader) instead of through the backend.
import { useEffect, useState } from 'react'
import { client } from './api.js'
import { bucketUploader } from './bucketUploader.js'

const MIME = ['video/webm;codecs=vp8,opus', 'video/webm']

export function useRecorder({ sid, token, stream, enabled }) {
  const [state, setState] = useState('idle') // idle | recording | error
  useEffect(() => {
    if (!enabled || !stream || typeof MediaRecorder === 'undefined') return
    const api = client(token)
    let rid = null
    let n = 0
    let rec = null
    let hiding = false
    let done = false
    let queue = Promise.resolve()
    let bucket = null
    const base = () => `/api/room/${sid}/recordings/${rid}`

    const sendChunk = (blob) => {
      const i = n++
      if (hiding) {
        // The page is going away: fire and forget (keepalive caps bodies at 64 KB).
        fetch(`${base()}/chunks/${i}`, { method: 'PUT', body: blob, keepalive: blob.size < 60_000, headers: { Authorization: `Bearer ${token}` } }).catch(() => {})
        return
      }
      queue = queue.then(() => api.raw('PUT', `/room/${sid}/recordings/${rid}/chunks/${i}`, blob)).catch(() => {})
    }
    const finish = (keepalive) => {
      if (done || !rid) return
      done = true
      if (bucket) {
        // pagehide: the last bytes go on the URLs already held and the idle sweep merges the part once they landed
        if (keepalive) bucket.hide()
        else queue = queue.then(() => bucket.end()).then(() => api.post(`/room/${sid}/recordings/${rid}/finish`)).catch(() => {})
        return
      }
      if (keepalive) fetch(`${base()}/finish`, { method: 'POST', keepalive: true, headers: { Authorization: `Bearer ${token}` } }).catch(() => {})
      else queue = queue.then(() => api.post(`/room/${sid}/recordings/${rid}/finish`)).catch(() => {})
    }
    const stop = (keepalive) => {
      if (rec && rec.state !== 'inactive') { rec.onstop = () => finish(keepalive); rec.stop() } else finish(keepalive)
    }
    const onHide = () => { hiding = true; stop(true) }

    let cancelled = false
    ;(async () => {
      try {
        const p = await api.post(`/room/${sid}/recordings`)
        rid = p.id
        if (p.upload) {
          bucket = bucketUploader(p.upload, {
            ping: (n) => api.post(`/room/${sid}/recordings/${rid}/next-part`, { done: n }),
            // no Authorization: the presigned URL is the permission (keepalive caps bodies at 64 KB)
            put: (url, blob, hiding) => fetch(url, { method: 'PUT', body: blob, keepalive: hiding && blob.size < 60_000 }).then((r) => r.ok),
          })
        }
        if (cancelled) return finish(false)
        const mimeType = MIME.find((m) => MediaRecorder.isTypeSupported(m))
        rec = new MediaRecorder(stream, mimeType ? { mimeType, videoBitsPerSecond: 1_000_000 } : undefined)
        rec.ondataavailable = (e) => {
          if (!e.data?.size) return
          if (bucket) bucket.data(e.data, hiding)
          else sendChunk(e.data)
        }
        rec.start(10_000)
        setState('recording')
      } catch {
        setState('error')
      }
    })()
    window.addEventListener('pagehide', onHide)
    return () => {
      cancelled = true
      window.removeEventListener('pagehide', onHide)
      stop(false)
      setState('idle')
    }
  }, [sid, token, stream, enabled])
  return state
}
