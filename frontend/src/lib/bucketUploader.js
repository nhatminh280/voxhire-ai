// A recording part that uploads straight to the bucket (backend media_store): fixed-size parts PUT to presigned URLs,
// one at a time and in order. `upload` is the {part_bytes, part, urls} the backend returned for the new part;
// ping(done) asks POST .../next-part (counts the uploaded parts, returns the URLs of parts done+1 and done+2);
// put(url, blob, hiding) PUTs one part and resolves to true when the bucket took it.
import { partSlicer } from './partSlicer.js'

export function bucketUploader(upload, { ping, put }) {
  const slicer = partSlicer(upload.part_bytes)
  let cur = { part: upload.part, urls: upload.urls }
  let done = 0 // parts uploaded (or given up) so far
  let busy = false // a PUT of part done+1 is in flight
  let queue = Promise.resolve()
  const spill = [] // full parts cut after pagehide, sent by hide()

  const refresh = async () => { cur = await ping(done) }
  const url = async () => { if (cur.part !== done + 1) await refresh(); return cur.urls[0] }
  const send = async (blob) => put(await url(), blob, false).catch(() => false)
  const putPart = async (blob) => {
    busy = true
    try {
      if (!(await send(blob))) { await refresh(); await send(blob) } // an expired URL: ask again, once
      done++ // a part refused twice leaves a gap; the parts after it keep their order
    } finally { busy = false }
    await refresh().catch(() => {})
  }
  const enqueue = (fn) => (queue = queue.then(fn).catch(() => {}))

  return {
    // every recorder chunk (10 s): full parts go up; a chunk that fills none still pings (the idle sweep's heartbeat)
    data(blob, hiding = false) {
      const parts = slicer.push(blob)
      if (hiding) { spill.push(...parts); return queue }
      return enqueue(async () => {
        for (const b of parts) await putPart(b)
        if (!parts.length) await refresh()
      })
    },
    // the recorder stopped normally: the rest goes up as the last part (the caller then posts finish)
    end() {
      return enqueue(async () => {
        const b = slicer.rest()
        if (b) await putPart(b)
      })
    },
    // pagehide: no time to ask for URLs, so at most what the two URLs already held can carry; the caller posts no
    // finish (the idle sweep merges the part once these PUTs had time to land)
    hide() {
      const bodies = [...spill.splice(0), slicer.rest()].filter(Boolean)
      if (cur.part !== done + 1) return 0
      const first = busy ? 1 : 0 // the URL of part done+1 is in use by the PUT in flight
      const sent = bodies.slice(0, 2 - first)
      sent.forEach((b, i) => { put(cur.urls[first + i], b, true).catch(() => {}) })
      return sent.length
    },
    get done() { return done },
    get idle() { return queue },
  }
}
