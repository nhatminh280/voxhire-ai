// Self-host MediaPipe (SOW-04 §5): copy the wasm of the INSTALLED package version and the
// face model into public/vendor/mediapipe/<version>/ — no CDN at runtime.
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'

const pkg = JSON.parse(readFileSync('node_modules/@mediapipe/tasks-vision/package.json', 'utf8'))
const dir = `public/vendor/mediapipe/${pkg.version}`
mkdirSync(`${dir}/wasm`, { recursive: true })
cpSync('node_modules/@mediapipe/tasks-vision/wasm', `${dir}/wasm`, { recursive: true })
const model = `${dir}/face_landmarker.task`
const MODEL_URL = 'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task'
// Slow or flaky networks: retry a few times with backoff before giving up.
async function downloadModel(attempts = 3) {
  for (let i = 1; ; i++) {
    try {
      const r = await fetch(MODEL_URL)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      writeFileSync(model, Buffer.from(await r.arrayBuffer()))
      return
    } catch (e) {
      if (i >= attempts) throw e
      console.warn(`[vendor] model download attempt ${i} failed (${e.message}); retrying`)
      await new Promise((resolve) => setTimeout(resolve, 2000 * i))
    }
  }
}
if (!existsSync(model)) {
  try {
    await downloadModel()
  } catch (e) {
    if (process.env.VENDOR_STRICT === '1') {
      console.error(`[vendor] face model download failed (${e.message}); VENDOR_STRICT=1, failing the build`)
      process.exit(1)
    }
    console.warn(`[vendor] face model not downloaded (${e.message}); look-away detection will report "not checked"`)
  }
}
writeFileSync('public/vendor/mediapipe/version.json', JSON.stringify({ version: pkg.version }))
console.log(`[vendor] mediapipe ${pkg.version} → ${dir}`)
