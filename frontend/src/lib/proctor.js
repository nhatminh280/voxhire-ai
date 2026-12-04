// Browser proctoring (SOW-04 §3). Every signal is evidence for a human: nothing here ever
// interrupts, warns or pauses the candidate. Every phase the backend proctors (Phase 2 since 29/11, #28/#29).
import { useEffect, useState } from 'react'
import { blendshapeMap, eyeGaze, eyesAway } from './eyeGaze.js'
import { client } from './api.js'
import { clipMemory, copiedText } from './clip.js'
import { newId } from './media.js'

const TAB_GRACE_MS = 500 // (user 04/12: catch a quick Alt+Tab peek; was 1500)
const FRAME_FPS = 2
const FRAME_KEEP_MS = 10_000
const VISION_TICK_MS = 250 // ~4 fps
const CALIBRATE_MS = 3000
// degrees from the calibrated baseline, chosen by cross-validation by subject on OEP (04/12, browser_cv.py: the most hits
// over chance with <= 4 false marks per 10 min; was 28/22 with 5 s)
const YAW_LIMIT = 12
const PITCH_LIMIT = 22

const allowed = (el) => !!(el && el.closest && el.closest('[data-proctor-allow]'))
const deviceKey = (d) => `${d.kind}:${d.deviceId || d.label}`
const deviceList = (ds) => ds.map((d) => ({ kind: d.kind, label: d.label || '(unnamed device)' }))

async function loadFaceLandmarker() {
  const { FaceLandmarker, FilesetResolver } = await import('@mediapipe/tasks-vision')
  const { version } = await (await fetch('/vendor/mediapipe/version.json')).json()
  const root = `/vendor/mediapipe/${version}`
  const fileset = await FilesetResolver.forVisionTasks(`${root}/wasm`)
  const opts = (delegate) => ({
    baseOptions: { modelAssetPath: `${root}/face_landmarker.task`, delegate },
    runningMode: 'VIDEO', numFaces: 3, outputFacialTransformationMatrixes: true, outputFaceBlendshapes: true,
    minFaceDetectionConfidence: 0.5, minFacePresenceConfidence: 0.5,
  })
  const webgl2 = !!document.createElement('canvas').getContext('webgl2')
  if (!webgl2) return FaceLandmarker.createFromOptions(fileset, opts('CPU'))
  try { return await FaceLandmarker.createFromOptions(fileset, opts('GPU')) } catch { return FaceLandmarker.createFromOptions(fileset, opts('CPU')) }
}

// Head pose (degrees) from MediaPipe's column-major 4×4 facial transformation matrix.
function headPose(m) {
  const d = m.data
  return { yaw: (Math.atan2(d[8], d[10]) * 180) / Math.PI, pitch: (Math.atan2(-d[9], d[5]) * 180) / Math.PI }
}

export function useProctoring({ sid, token, enabled, aiVision, videoEl, profile = 'standard' }) {
  const [status, setStatus] = useState({ face: aiVision ? 'loading' : 'off' })

  useEffect(() => {
    if (!enabled) return
    const api = client(token)
    const strict = profile === 'strict'
    const GAZE_MS = strict ? 3000 : 4000
    const FACES_MS = strict ? 1500 : 2000
    const cleanups = []
    const open = new Map() // kind -> episode id (one open episode per kind)
    let alive = true

    const post = (episode_id, kind, phase, at, details = {}) =>
      api.post(`/room/${sid}/proctor-event`, { episode_id, kind, phase, client_now: Date.now(), at, details }).catch(() => {})
    const instant = (kind, details) => post(newId(), kind, 'instant', Date.now(), details)
    const start = (kind, at, details) => {
      if (open.has(kind)) return null
      const id = newId()
      open.set(kind, id)
      post(id, kind, 'start', at, details)
      return id
    }
    const end = (kind, at = Date.now(), details) => {
      const id = open.get(kind)
      if (!id) return
      open.delete(kind)
      post(id, kind, 'end', at, details)
    }
    const on = (target, ev, fn, opts) => { target.addEventListener(ev, fn, opts); cleanups.push(() => target.removeEventListener(ev, fn, opts)) }

    // ── left the page (visibility hidden or window blur beyond the grace) ──
    let awaySince = null
    let awayVia = null
    let awayTimer = null
    const goneAway = (via) => {
      if (awaySince != null) { if (via === 'hidden') awayVia = 'hidden'; return }
      awaySince = Date.now()
      awayVia = via
      awayTimer = setTimeout(() => {
        start('tab_switch', awaySince, { via: awayVia, note: awayVia === 'blur' ? 'window lost focus (likely Alt+Tab)' : 'page hidden' })
      }, TAB_GRACE_MS)
    }
    const back = () => {
      if (document.visibilityState !== 'visible' || !document.hasFocus()) return
      clearTimeout(awayTimer)
      if (awaySince != null) end('tab_switch', Date.now(), { duration_ms: Date.now() - awaySince })
      awaySince = null
    }
    on(document, 'visibilitychange', () => (document.visibilityState === 'hidden' ? goneAway('hidden') : back()))
    on(window, 'blur', () => goneAway('blur'))
    on(window, 'focus', back)
    cleanups.push(() => clearTimeout(awayTimer))

    // ── second screen ──
    if (typeof screen.isExtended === 'boolean') {
      const check = () => (screen.isExtended ? start('secondary_monitor', Date.now(), { extended: true }) : end('secondary_monitor'))
      check()
      on(screen, 'change', check)
      const id = setInterval(check, 5000)
      cleanups.push(() => clearInterval(id))
    } else instant('detection_unsupported', { detector: 'window_management', note: 'second screen cannot be checked in this browser' })

    // ── USB is never visible to a web page (T10) ──
    instant('detection_unsupported', { detector: 'usb', note: 'USB devices cannot be checked by a web browser' })

    // ── devices (camera / mic / speaker plugged or unplugged) ──
    let known = null
    const IO = ['audioinput', 'videoinput', 'audiooutput']
    const snapshot = async () => (await navigator.mediaDevices.enumerateDevices()).filter((d) => IO.includes(d.kind))
    snapshot().then((ds) => {
      if (!alive) return
      known = new Map(ds.map((d) => [deviceKey(d), d]))
      instant('device_change', { inventory: true, devices: deviceList(ds) })
    }).catch(() => {})
    on(navigator.mediaDevices, 'devicechange', async () => {
      if (!known) return
      const ds = await snapshot().catch(() => null)
      if (!ds || !alive) return
      const now = new Map(ds.map((d) => [deviceKey(d), d]))
      const added = ds.filter((d) => !known.has(deviceKey(d)))
      const removed = [...known.values()].filter((d) => !now.has(deviceKey(d)))
      known = now
      if (added.length || removed.length) instant('device_change', { added: deviceList(added), removed: deviceList(removed) })
    })

    // ── keys and clipboard ──
    on(window, 'keydown', (e) => {
      const k = e.key?.toLowerCase()
      const mod = e.ctrlKey || e.metaKey
      let combo = null
      if (e.key === 'F12') combo = 'F12'
      else if (mod && e.shiftKey && ['i', 'j', 'c'].includes(k)) combo = `${e.metaKey ? 'Cmd' : 'Ctrl'}+Shift+${k.toUpperCase()}`
      else if (e.metaKey && e.altKey && ['i', 'j', 'c'].includes(k)) combo = `Cmd+Opt+${k.toUpperCase()}`
      if (combo) instant('key_shortcut', { key: combo, note: 'developer tools' })
    }, true)
    on(window, 'keyup', (e) => { if (e.key === 'PrintScreen') instant('key_shortcut', { key: 'PrintScreen' }) }, true)
    const clip = clipMemory() // hash of the editor's last copy / cut (#34): a paste of it is internal
    for (const ev of ['copy', 'cut', 'paste']) {
      on(document, ev, (e) => {
        if (allowed(e.target)) {
          if (ev === 'paste') {
            const text = e.clipboardData?.getData('text') || ''
            if (text.length > 200) instant('paste_large', clip.isInternal(text) ? { length: text.length, internal: true } : { length: text.length })
          }
          return
        }
        if (ev !== 'paste') clip.forget() // the clipboard now holds something from outside the editor
        instant('key_shortcut', { key: ev, note: `${ev} outside the editor` })
      }, true)
    }
    for (const ev of ['copy', 'cut']) { // bubble phase: after the editor put its text on the clipboard
      on(document, ev, (e) => { if (allowed(e.target)) clip.remember(copiedText(e)) })
    }

    // ── AI vision: look-away / extra faces + evidence frames ──
    const frames = [] // { t, blob }
    const uploadFrames = (episodeId, startAt) => {
      const wait = Math.max(0, startAt + 3000 - Date.now())
      const t = setTimeout(async () => {
        const pick = []
        for (let i = -3; i <= 3; i++) {
          const target = startAt + i * 1000
          let best = null
          for (const f of frames) if (!best || Math.abs(f.t - target) < Math.abs(best.t - target)) best = f
          if (best && Math.abs(best.t - target) < 1500) pick.push(best)
        }
        if (!pick.length) return
        const fd = new FormData()
        pick.forEach((f, i) => fd.append('files', f.blob, `${i}.jpg`))
        api.post(`/room/${sid}/integrity/${episodeId}/frames`, fd).catch(() => {})
      }, wait)
      cleanups.push(() => clearTimeout(t))
    }

    if (aiVision) {
      const el = () => (videoEl && 'current' in videoEl ? videoEl.current : videoEl)
      const canvas = document.createElement('canvas')
      canvas.width = 320
      canvas.height = 240
      const ctx = canvas.getContext('2d')
      const frameId = setInterval(() => {
        const v = el()
        if (!v || v.readyState < 2) return
        ctx.drawImage(v, 0, 0, 320, 240)
        const t = Date.now()
        canvas.toBlob((b) => {
          if (!b) return
          frames.push({ t, blob: b })
          while (frames.length && t - frames[0].t > FRAME_KEEP_MS) frames.shift()
        }, 'image/jpeg', 0.6)
      }, 1000 / FRAME_FPS)
      cleanups.push(() => clearInterval(frameId))

      let landmarker = null
      let visionId = null
      loadFaceLandmarker().then((lm) => {
        if (!alive) { lm.close(); return }
        landmarker = lm
        setStatus({ face: 'on' })
        const t0 = Date.now()
        const samples = []
        const eyeSamples = []
        let base = null
        let eyeBase = null
        let awayFrom = null // when the face went away / turned
        let runHead = false // the current away run had a no-face or head-turned frame (else it is eyes only)
        let backFrom = null
        let multiFrom = null
        let singleFrom = null
        let lastTs = 0
        let failures = 0
        visionId = setInterval(() => {
          const v = el()
          if (!v || v.readyState < 2 || !v.videoWidth) return
          const ts = Math.max(performance.now(), lastTs + 1)
          lastTs = ts
          let res
          try { res = landmarker.detectForVideo(v, ts); failures = 0 } catch {
            if (++failures === 8) { // e.g. no WebGL: the model loads but cannot read video frames
              clearInterval(visionId)
              setStatus({ face: 'unsupported' })
              instant('detection_unsupported', { detector: 'face', note: 'look-away not checked (camera frames unreadable)' })
            }
            return
          }
          const now = Date.now()
          const n = res.faceLandmarks?.length || 0
          const pose = n && res.facialTransformationMatrixes?.[0] ? headPose(res.facialTransformationMatrixes[0]) : null
          // eye direction as the server measures it (eyeGaze.js); null parts are skipped
          const eyes = n ? eyeGaze(res.faceLandmarks[0], blendshapeMap(res.faceBlendshapes?.[0]?.categories), v.videoWidth, v.videoHeight) : null
          if (!base) { // calibrate the head-pose and eye baselines for the first 3 s
            if (pose) samples.push(pose)
            if (eyes) eyeSamples.push(eyes)
            if (now - t0 < CALIBRATE_MS) return
            const avg = (k) => (samples.length ? samples.reduce((s, p) => s + p[k], 0) / samples.length : 0)
            base = { yaw: avg('yaw'), pitch: avg('pitch') }
            const eyeAvg = (i) => {
              const xs = eyeSamples.map((e) => e[i]).filter((x) => x != null)
              return xs.length ? xs.reduce((s, x) => s + x, 0) / xs.length : 0
            }
            eyeBase = [eyeAvg(0), eyeAvg(1)]
          }
          const headAway = n === 0 || (pose && (Math.abs(pose.yaw - base.yaw) > YAW_LIMIT || Math.abs(pose.pitch - base.pitch) > PITCH_LIMIT))
          const away = headAway || eyesAway(eyes, eyeBase)
          if (away) {
            backFrom = null
            if (awayFrom == null) {
              awayFrom = now
              if (!open.has('gaze_away')) runHead = false // inside an open episode a short return keeps what it was
            }
            runHead ||= !!headAway
            if (now - awayFrom >= GAZE_MS && !open.has('gaze_away')) {
              // eyes only (head in range all along): the backend lists it, does not count it (OEP measure 04/12)
              const reason = n === 0 ? 'no_face' : runHead ? 'head_turned' : 'eyes'
              const id = start('gaze_away', awayFrom, { reason, profile })
              if (id) uploadFrames(id, awayFrom)
            }
          } else {
            awayFrom = null
            if (open.has('gaze_away')) { backFrom ??= now; if (now - backFrom >= 1000) end('gaze_away', backFrom) }
          }
          if (n >= 2) {
            singleFrom = null
            multiFrom ??= now
            if (now - multiFrom >= FACES_MS && !open.has('multiple_faces')) {
              const id = start('multiple_faces', multiFrom, { faces: n })
              if (id) uploadFrames(id, multiFrom)
            }
          } else {
            multiFrom = null
            if (open.has('multiple_faces')) { singleFrom ??= now; if (now - singleFrom >= 1000) end('multiple_faces', singleFrom) }
          }
        }, VISION_TICK_MS)
      }).catch(() => {
        if (!alive) return
        setStatus({ face: 'unsupported' })
        instant('detection_unsupported', { detector: 'face', note: 'look-away not checked (model could not load)' })
      })
      cleanups.push(() => { clearInterval(visionId); landmarker?.close() })
    }

    return () => {
      alive = false
      for (const kind of [...open.keys()]) end(kind)
      cleanups.forEach((f) => f())
    }
  }, [sid, token, enabled, aiVision, videoEl, profile])

  return status
}
