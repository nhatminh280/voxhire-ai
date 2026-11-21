// Self-host MediaPipe (SOW-04 §5): copy the wasm of the INSTALLED package version and the
// face model into public/vendor/mediapipe/<version>/ — no CDN at runtime.
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'

const pkg = JSON.parse(readFileSync('node_modules/@mediapipe/tasks-vision/package.json', 'utf8'))
const dir = `public/vendor/mediapipe/${pkg.version}`
mkdirSync(`${dir}/wasm`, { recursive: true })
cpSync('node_modules/@mediapipe/tasks-vision/wasm', `${dir}/wasm`, { recursive: true })
const model = `${dir}/face_landmarker.task`
if (!existsSync(model)) {
  try {
    const r = await fetch('https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task')
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    writeFileSync(model, Buffer.from(await r.arrayBuffer()))
  } catch (e) {
    console.warn(`[vendor] face model not downloaded (${e.message}); look-away detection will report "not checked"`)
  }
}
writeFileSync('public/vendor/mediapipe/version.json', JSON.stringify({ version: pkg.version }))
console.log(`[vendor] mediapipe ${pkg.version} → ${dir}`)
