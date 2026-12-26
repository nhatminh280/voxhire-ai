// Loudness (0..1) of an audio source, read once per animation frame by the faces. Not React state: a face redraws
// from this value every frame and a re-render per frame would be the avatar's biggest cost.
const clamp01 = (x) => Math.max(0, Math.min(1, x))

export function createMeter() {
  let ctx = null
  let an = null
  let buf = null
  let src = null
  let audible = false
  let level = 0
  let tone = 0.5
  let fbuf = null
  let last = 0
  const elements = new WeakMap() // createMediaElementSource may be called once per element

  const ensure = () => {
    if (ctx) return
    const Ctx = window.AudioContext || window.webkitAudioContext
    ctx = new Ctx()
    an = ctx.createAnalyser()
    an.fftSize = 1024
    an.smoothingTimeConstant = 0
    buf = new Float32Array(an.fftSize)
    fbuf = new Uint8Array(an.frequencyBinCount)
  }
  const attach = (node, out) => {
    ensure()
    try { src?.disconnect() } catch { /* already gone */ }
    src = node
    src.connect(an)
    an.disconnect()
    audible = out
    if (out) an.connect(ctx.destination)
    ctx.resume?.().catch(() => {})
  }

  return {
    /** A MediaStream that something else already plays (the LiveKit track) or must stay silent (the mic). */
    useStream(stream) { ensure(); attach(ctx.createMediaStreamSource(stream), false) },
    /** An <audio> element: the meter plays it out itself, because the element is routed through the context. */
    useElement(el) {
      ensure()
      let node = elements.get(el)
      if (!node) { node = ctx.createMediaElementSource(el); elements.set(el, node) }
      attach(node, true)
    },
    get audible() { return audible },
    get tone() { return tone }, // spectral centroid of the voice, 0 (dark: o/u) .. 1 (bright: e/i), held while quiet
    get level() { return level }, // last value read, for a readout (does not advance the smoothing)
    read(now = performance.now()) {
      if (!an) return 0
      an.getFloatTimeDomainData(buf)
      let s = 0
      for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i]
      const raw = clamp01(Math.sqrt(s / buf.length) * 6)
      const dt = Math.min(0.1, (now - last) / 1000)
      last = now
      level += (raw - level) * (1 - Math.exp(-dt / (raw > level ? 0.04 : 0.13))) // fast attack, slower release
      if (raw > 0.05) {
        an.getByteFrequencyData(fbuf)
        const hz = ctx.sampleRate / an.fftSize
        let num = 0
        let den = 0
        for (let i = 2, end = Math.min(fbuf.length, Math.floor(4000 / hz)); i < end; i++) { num += i * hz * fbuf[i]; den += fbuf[i] }
        if (den > 0) tone += (clamp01((num / den - 500) / 2000) - tone) * (1 - Math.exp(-dt / 0.08))
      }
      return level
    },
    close() {
      try { src?.disconnect() } catch { /* already gone */ }
      src = null
      ctx?.close().catch(() => {})
      ctx = null
      an = null
      level = 0
    },
  }
}
