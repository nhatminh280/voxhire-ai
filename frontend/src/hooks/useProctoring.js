import { useEffect, useRef } from 'react'
import { errorText } from '@/utils/errorText.js'
import { newEventId } from '@/api/client.js'
import { uploadFrames } from '@/api/integrity.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'
import {
  describeDevices,
  describeDiff,
  diffDevices,
  hasChanges,
  normalizeDevices,
} from '@/utils/deviceDiff.js'
import { createEpisode } from '@/utils/episode.js'
import { createFrameBuffer } from '@/utils/frameBuffer.js'
import { reportProctorEvent } from '@/utils/interviews.js'
import {
  ALLOW_SELECTOR,
  SHORTCUT_DEBOUNCE_MS,
  classifyClipboard,
  classifyKey,
  createDebouncer,
} from '@/utils/keyShortcuts.js'

// Anti-cheat proctoring for the live interview (v2, SOW-13 P7/P8). Detects
// several things from the candidate's browser and reports each to the backend
// (which stores it as an integrity event, logs it and forwards its start to
// the interview agent):
//   1. secondary_monitor   — an external/extended display is connected
//   2. tab_switch          — the candidate left the interview tab/window
//   3. gaze_away           — the candidate looked away from the screen too long
//   4. multiple_faces      — a second person is visible in the camera frame
//   5. phone_detected      — a phone is visible in the camera frame
//   6. device_change       — the camera / mic / speaker inventory at the start
//                            ("initial: …"), then every plug-in / unplug
//   7. key_shortcut        — developer tools keys, PrintScreen, copy / cut /
//                            paste outside an editor (data-proctor-allow)
//
// A condition that lasts (1-5) is ONE event per episode: a start report (with
// started_ts = when the condition STARTED, not when its threshold fired) and
// an end report with the same event_id when it clears. Every report carries
// client_now, so the server moves the times onto its own clock. A look-away,
// a second face or a phone also uploads 7 camera frames over
// [start − 3 s, start + 3 s] (utils/frameBuffer.js).
//
// Detection that the browser cannot perform (e.g. no Window Management API on
// Firefox/Safari/non-HTTPS) is reported once as `detection_unsupported` so the
// report knows it could not be checked, rather than silently passing — and
// "usb" always: a web page cannot list USB devices (decision P8).
//
// All reporting is fire-and-forget: proctoring never disrupts the interview.

// Get proctoring config from vite config (exposed via define)
// eslint-disable-next-line no-undef
const PROCTORING = typeof __PROCTORING__ !== 'undefined' ? __PROCTORING__ : {}

// Use values from config (required - no fallback defaults)
// If config is missing, values will be undefined and cause errors
const FLICKER_MS = PROCTORING.flicker_ms
const BLUR_GRACE_MS = PROCTORING.blur_grace_ms
// How often the display setup is re-checked (no event for screen.isExtended).
const MONITOR_REPEAT_MS = PROCTORING.monitor_repeat_ms
const MULTI_GRACE_MS = PROCTORING.multi_grace_ms
const PHONE_GRACE_MS = PROCTORING.phone_grace_ms
const MEDIAPIPE_VERSION = PROCTORING.medipipe_version
const WASM_BASE = `${PROCTORING.wasm_base}@${MEDIAPIPE_VERSION}/wasm`
const MODEL_URL = PROCTORING.face_model_url
const OBJECT_MODEL_URL = PROCTORING.object_model_url
const MIN_FACE_DETECTION_CONFIDENCE = PROCTORING.min_face_detection_confidence

// v2 keys (with defaults, so an older config still works)
// A look back shorter than this does not end a look-away event.
const GAZE_END_GRACE_MS = PROCTORING.gaze_end_grace_ms ?? 1000
// One plug-in fires several devicechange events: settle before comparing.
const DEVICE_SETTLE_MS = PROCTORING.device_settle_ms ?? 500
const SHORTCUT_REPEAT_MS = PROCTORING.shortcut_debounce_ms ?? SHORTCUT_DEBOUNCE_MS
const FRAME_OPTIONS = {
  fps: PROCTORING.frame_fps ?? 2,
  width: PROCTORING.frame_width ?? 320,
  quality: PROCTORING.frame_quality ?? 0.6,
  keepMs: PROCTORING.frame_keep_ms ?? 12_000,
}
// Kinds whose start uploads the camera frames around it.
const FRAME_KINDS = new Set(['gaze_away', 'multiple_faces', 'phone_detected'])

const seconds = (ms) => (Math.max(0, ms) / 1000).toFixed(1)

export function useProctoring(
  interviewId,
  active,
  stream,
  {
    enableGaze = PROCTORING.enable_gaze,
    gazeThresholdMs = PROCTORING.gaze_threshold_ms,
    gazeIntervalMs = PROCTORING.gaze_interval_ms,
    // A second face in frame is a strong cheating signal (someone helping). Run
    // off the SAME face model — cheap. Fire fast: a brief sustained appearance.
    enableMultiFace = PROCTORING.enable_multi_face,
    multiFaceThresholdMs = PROCTORING.multi_face_threshold_ms,
    // Ignore a second face smaller than this fraction of the frame width — a
    // tiny face in frame is almost always a poster/photo/reflection in the
    // background, the main multi-face false-positive source, not a real helper
    // sitting next to the candidate.
    multiFaceMinSizeRatio = PROCTORING.multi_face_min_size_ratio,
    // Phone detection runs a separate, light object-detector pass on the camera.
    // The detector flickers, so thresholds are low and a grace window (below)
    // bridges dropped frames instead of resetting on every miss.
    enablePhone = PROCTORING.enable_phone,
    phoneThresholdMs = PROCTORING.phone_threshold_ms,
    phoneIntervalMs = PROCTORING.phone_interval_ms,
    phoneScore = PROCTORING.phone_score_threshold,
    // v2: evidence frames, the device watch and the shortcut watch.
    enableFrames = PROCTORING.enable_frames ?? true,
    enableDevices = PROCTORING.enable_devices ?? true,
    enableShortcuts = PROCTORING.enable_shortcuts ?? true,
    // Where copy / cut / paste is normal work (editors): not reported.
    allowSelector = ALLOW_SELECTOR,
  } = {},
) {
  // Keep the latest stream without re-running the whole effect.
  const streamRef = useRef(stream)
  useEffect(() => {
    streamRef.current = stream
  }, [stream])

  // Evidence frames: a short ring buffer of the camera while proctoring runs.
  const framesRef = useRef(null)
  useEffect(() => {
    if (!active || !stream || !enableFrames) return undefined
    const buffer = createFrameBuffer(stream, FRAME_OPTIONS)
    framesRef.current = buffer
    return () => {
      buffer?.stop()
      if (framesRef.current === buffer) framesRef.current = null
    }
  }, [active, stream, enableFrames])

  useEffect(() => {
    if (!active || !interviewId) return

    let disposed = false
    const cleanups = []
    const events = createEventLog(interviewId, (ev) => {
      if (enableFrames && FRAME_KINDS.has(ev.kind)) attachFrames(interviewId, ev, framesRef.current)
    })

    // ── 1. Secondary monitor ────────────────────────────────────────────────
    // `screen.isExtended` is readable without permission in Chromium; the full
    // Window Management API (getScreenDetails) additionally gives a live
    // `screenschange` event and the screen count. Both are Chromium + secure
    // context only — anything else is reported as unsupported once. The setup
    // is re-checked every MONITOR_REPEAT_MS: one event while a second screen
    // stays connected, ended when it is unplugged.
    let screenDetails = null
    const evaluateMonitor = () => {
      if (disposed) return
      const extended = window.screen?.isExtended === true
      const count = screenDetails?.screens?.length ?? (extended ? 2 : 1)
      if (extended || count > 1) {
        events.start(
          'secondary_monitor',
          'high',
          `${count} display(s) connected (extended=${extended}).`,
        )
      } else {
        events.end('secondary_monitor')
      }
    }
    const monitorSupported =
      typeof window.screen?.isExtended === 'boolean' ||
      typeof window.getScreenDetails === 'function'
    if (typeof window.getScreenDetails === 'function') {
      window
        .getScreenDetails()
        .then((details) => {
          if (disposed) return
          screenDetails = details
          evaluateMonitor()
          details.addEventListener('screenschange', evaluateMonitor)
          cleanups.push(() =>
            details.removeEventListener('screenschange', evaluateMonitor),
          )
        })
        .catch((e) => {
          // Permission denied — fall back to isExtended only (handled below).
          if (typeof window.screen?.isExtended !== 'boolean' && !disposed) {
            events.once(
              'detection_unsupported',
              'info',
              `Window Management permission unavailable: ${errorText(e)}`,
            )
          }
        })
    } else {
      evaluateMonitor()
    }
    if (monitorSupported) {
      const monitorTimer = setInterval(evaluateMonitor, MONITOR_REPEAT_MS)
      cleanups.push(() => clearInterval(monitorTimer))
    } else {
      events.once(
        'detection_unsupported',
        'info',
        'This browser cannot detect external monitors (Window Management API ' +
          'requires Chromium over HTTPS).',
      )
    }

    // ── 2. Tab switch / window blur ──────────────────────────────────────────
    // The event STARTS the moment the candidate leaves (after a short grace to
    // ignore focus blips; started_ts = when they left) and ENDS when they come
    // back ("left the page for N s"). Both Chromium events are used:
    // `visibilitychange→hidden` fires when switching tabs or minimizing; `blur`
    // fires when focus moves to another window/app (Alt+Tab never reaches the
    // page — it shows up as this focus loss).
    let awaySince = 0
    let awayHow = ''
    let awayTimer = null
    const clearAwayTimer = () => {
      if (awayTimer) {
        clearTimeout(awayTimer)
        awayTimer = null
      }
    }
    // `viaBlur` marks a bare window-blur trigger. A blur is noisy: an OS popup,
    // a Bluetooth / audio-device-switch dialog, or a system notification steals
    // focus for a fraction of a second without the candidate leaving. So a blur
    // waits the longer BLUR_GRACE_MS and is only counted if focus is STILL gone
    // when the timer fires. A real tab switch / minimize comes through
    // `visibilitychange → hidden`, which still reports on the short flicker grace.
    const goAway = (viaBlur = false) => {
      if (!viaBlur) awayHow = 'the tab was hidden'
      if (awaySince) return // already away — don't restart the timer
      awaySince = Date.now()
      if (viaBlur) awayHow = 'the window lost focus, likely Alt+Tab'
      awayTimer = setTimeout(() => {
        awayTimer = null
        // Re-verify the candidate is genuinely away. A transient focus-steal
        // (e.g. connecting a Bluetooth headset pops an OS dialog) returns focus
        // quickly; if the window is visible and focused again it was not a real
        // departure — treat it as a return instead of reporting a false positive.
        if (document.visibilityState === 'visible' && document.hasFocus()) {
          comeBack()
          return
        }
        events.start('tab_switch', 'high', `Left the page (${awayHow}).`, awaySince)
      }, viaBlur ? BLUR_GRACE_MS : FLICKER_MS)
    }
    const comeBack = () => {
      clearAwayTimer()
      if (awaySince) {
        events.end(
          'tab_switch',
          `Left the page for ${seconds(Date.now() - awaySince)} s (${awayHow}).`,
        )
      }
      awaySince = 0
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') goAway(false)
      else comeBack()
    }
    const onBlur = () => goAway(true)
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('blur', onBlur)
    window.addEventListener('focus', comeBack)
    cleanups.push(() => {
      clearAwayTimer()
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('blur', onBlur)
      window.removeEventListener('focus', comeBack)
    })

    // ── 3. Gaze + multiple faces (MediaPipe FaceLandmarker on the camera) ─────
    if (enableGaze || enableMultiFace) {
      let faceCount = 0
      const gaze = createEpisode({
        thresholdMs: gazeThresholdMs,
        endGraceMs: GAZE_END_GRACE_MS,
        onStart: (since) => events.start(
          'gaze_away',
          'high',
          `Candidate looked away / off-camera for over ${(gazeThresholdMs / 1000).toFixed(0)}s.`,
          since,
        ),
        onEnd: (endedTs, since) => events.end(
          'gaze_away', `Candidate looked away / off-camera for ${seconds(endedTs - since)} s.`, endedTs,
        ),
      })
      const faces = createEpisode({
        thresholdMs: multiFaceThresholdMs,
        startGraceMs: MULTI_GRACE_MS,
        endGraceMs: MULTI_GRACE_MS,
        onStart: (since) => events.start(
          'multiple_faces', 'high', `${faceCount} faces detected in the camera frame.`, since,
        ),
        onEnd: (endedTs, since) => events.end(
          'multiple_faces', `More than one face in the camera frame for ${seconds(endedTs - since)} s.`,
          endedTs,
        ),
      })
      cleanups.push(startGazeDetection({
        getStream: () => streamRef.current,
        intervalMs: gazeIntervalMs,
        enableMultiFace,
        onSample: (result, now) => {
          // Only count faces big enough to be a real person in the room; small
          // background faces (posters, photos, reflections) are filtered out.
          faceCount = significantFaceCount(result, multiFaceMinSizeRatio)
          if (enableMultiFace) faces.update(faceCount >= 2, now)
          if (enableGaze) gaze.update(isLookingAway(result), now)
        },
        report: (e) => events.once(e.kind, e.severity, e.detail),
        isDisposed: () => disposed,
      }))
    }

    // ── 4. Phone in frame (MediaPipe ObjectDetector on the camera) ────────────
    if (enablePhone) {
      const phone = createEpisode({
        thresholdMs: phoneThresholdMs,
        startGraceMs: PHONE_GRACE_MS,
        endGraceMs: PHONE_GRACE_MS,
        onStart: (since) => events.start(
          'phone_detected', 'high', 'A phone was detected in the camera frame.', since,
        ),
        onEnd: (endedTs, since) => events.end(
          'phone_detected', `A phone was in the camera frame for ${seconds(endedTs - since)} s.`,
          endedTs,
        ),
      })
      cleanups.push(startObjectDetection({
        getStream: () => streamRef.current,
        intervalMs: phoneIntervalMs,
        scoreThreshold: phoneScore,
        onSample: (hasPhone, now) => phone.update(hasPhone, now),
        report: (e) => events.once(e.kind, e.severity, e.detail),
        isDisposed: () => disposed,
      }))
    }

    // ── 5. Devices (camera / mic / speaker) + what cannot be checked ──────────
    // A web page cannot list USB devices without a user prompt (decision P8).
    events.once('detection_unsupported', 'info', 'usb')
    if (enableDevices) cleanups.push(startDeviceWatch(events, () => disposed))

    // ── 6. Shortcuts: devtools keys, PrintScreen, copy / cut / paste ─────────
    if (enableShortcuts) cleanups.push(startShortcutWatch(events, allowSelector))

    return () => {
      disposed = true
      cleanups.forEach((fn) => {
        try {
          fn?.()
        } catch {
          /* noop */
        }
      })
      // A condition still on when monitoring stops (the interview ended while
      // the candidate looked away) ends now.
      events.closeAll()
    }
  }, [
    interviewId,
    active,
    enableGaze,
    gazeThresholdMs,
    gazeIntervalMs,
    enableMultiFace,
    multiFaceThresholdMs,
    multiFaceMinSizeRatio,
    enablePhone,
    phoneThresholdMs,
    phoneIntervalMs,
    phoneScore,
    enableFrames,
    enableDevices,
    enableShortcuts,
    allowSelector,
  ])
}

// The page's integrity events: at most one open event per kind.
//   start(kind, severity, detail, startedTs) → the open event (sent once)
//   end(kind, detail?, endedTs?)              → the end update (same event_id),
//                                              sent after the start
//   once(kind, severity, detail)              → an instant event (no end)
// Every report is stamped with the browser's clock (client_now) when sent.
function createEventLog(interviewId, onStart) {
  const open = new Map()
  const send = (body) =>
    reportProctorEvent(interviewId, { ...body, ts: Date.now(), client_now: Date.now() })

  const start = (kind, severity, detail, startedTs = Date.now()) => {
    if (open.has(kind)) return open.get(kind)
    const ev = { id: newEventId(), kind, severity, detail, startedTs }
    ev.sent = send({ kind, severity, detail, event_id: ev.id, started_ts: startedTs })
    open.set(kind, ev)
    onStart?.(ev)
    return ev
  }

  const end = (kind, detail, endedTs = Date.now()) => {
    const ev = open.get(kind)
    if (!ev) return
    open.delete(kind)
    // After the start, so the server has the event to close.
    ev.sent.finally(() => send({
      kind,
      severity: ev.severity,
      detail: detail || ev.detail,
      event_id: ev.id,
      started_ts: ev.startedTs,
      ended_ts: Math.max(endedTs, ev.startedTs),
    }))
  }

  const once = (kind, severity, detail) =>
    send({ kind, severity, detail, event_id: newEventId(), started_ts: Date.now() })

  return {
    start,
    end,
    once,
    closeAll: () => [...open.keys()].forEach((kind) => end(kind)),
  }
}

// Upload the frames of [start − 3 s, start + 3 s] once the start is stored
// and the +3 s frame exists. Best effort.
function attachFrames(interviewId, ev, buffer) {
  if (!buffer) return
  Promise.all([ev.sent, buffer.evidence(ev.startedTs)])
    .then(([stored, picks]) => {
      if (!stored || !picks.length) return null
      return uploadFrames(
        interviewId,
        ev.id,
        picks.map((p) => p.frame.blob),
        picks.map((p) => p.offsetMs),
        candidateHeaders(interviewId),
      )
    })
    .catch((e) => console.warn('[proctor] evidence frames not uploaded:', e))
}

// Cameras / microphones / speakers: the inventory once ("initial: …", low),
// then every change (medium). Returns a cleanup function.
function startDeviceWatch(events, isDisposed) {
  const media = navigator.mediaDevices
  if (typeof media?.enumerateDevices !== 'function') {
    events.once(
      'detection_unsupported',
      'info',
      'This browser cannot list cameras, microphones or speakers.',
    )
    return () => {}
  }
  let known = null
  let timer = null
  const list = () => media.enumerateDevices().then(normalizeDevices)
  list()
    .then((devices) => {
      if (isDisposed()) return
      known = devices
      events.once('device_change', 'low', `initial: ${describeDevices(devices)}`)
    })
    .catch(() => {})
  const onChange = () => {
    clearTimeout(timer)
    timer = setTimeout(() => {
      list()
        .then((devices) => {
          if (isDisposed() || !known) return
          const diff = diffDevices(known, devices)
          known = devices
          if (hasChanges(diff)) events.once('device_change', 'medium', describeDiff(diff))
        })
        .catch(() => {})
    }, DEVICE_SETTLE_MS)
  }
  media.addEventListener?.('devicechange', onChange)
  return () => {
    clearTimeout(timer)
    media.removeEventListener?.('devicechange', onChange)
  }
}

// Developer tools keys, PrintScreen (keydown / keyup — Windows only sends a
// keyup for it) and copy / cut / paste outside `allowSelector`; one report
// per shortcut per SHORTCUT_REPEAT_MS. Capture phase: an editor that stops
// propagation still lets the page see it. Returns a cleanup function.
function startShortcutWatch(events, allowSelector) {
  const due = createDebouncer(SHORTCUT_REPEAT_MS)
  const report = (hit) => {
    if (hit && due(hit.id, Date.now())) events.once('key_shortcut', 'low', hit.label)
  }
  const onKey = (e) => report(classifyKey(e))
  const isAllowed = (node) => {
    const el = node?.nodeType === 1 ? node : node?.parentElement
    try {
      return Boolean(el?.closest?.(allowSelector))
    } catch {
      return false // an invalid selector allows nothing
    }
  }
  const onClipboard = (e) => report(classifyClipboard(e.type, isAllowed(e.target)))
  const clipboardTypes = ['copy', 'cut', 'paste']
  window.addEventListener('keydown', onKey, true)
  window.addEventListener('keyup', onKey, true)
  clipboardTypes.forEach((type) => document.addEventListener(type, onClipboard, true))
  return () => {
    window.removeEventListener('keydown', onKey, true)
    window.removeEventListener('keyup', onKey, true)
    clipboardTypes.forEach((type) => document.removeEventListener(type, onClipboard, true))
  }
}

// Loads MediaPipe lazily and runs face-landmark detection on the camera
// stream; every result goes to `onSample(result, now)` (the hook turns it
// into gaze_away and multiple_faces episodes). Returns a cleanup function;
// degrades gracefully if MediaPipe can't load (reported once via `report`).
function startGazeDetection({
  getStream,
  intervalMs,
  enableMultiFace = true,
  onSample,
  report,
  isDisposed,
}) {
  let landmarker = null
  let video = null
  let timer = null
  let stopped = false

  const stop = () => {
    stopped = true
    if (timer) clearInterval(timer)
    timer = null
    try {
      landmarker?.close?.()
    } catch {
      /* noop */
    }
    if (video) {
      video.srcObject = null
      video.remove()
      video = null
    }
  }

  ;(async () => {
    let stream = getStream()
    if (!stream) {
      // Camera may attach slightly after connect — wait briefly.
      await new Promise((r) => setTimeout(r, 800))
      stream = getStream()
    }
    if (!stream || stopped || isDisposed()) return

    let FaceLandmarker, FilesetResolver
    try {
      ({ FaceLandmarker, FilesetResolver } = await import('@mediapipe/tasks-vision'))
    } catch (e) {
      report({
        kind: 'detection_unsupported',
        severity: 'info',
        detail: `Gaze detection unavailable (MediaPipe failed to load): ${errorText(e)}`,
      })
      return
    }

    try {
      const fileset = await FilesetResolver.forVisionTasks(WASM_BASE)
      landmarker = await FaceLandmarker.createFromOptions(fileset, {
        baseOptions: { modelAssetPath: MODEL_URL, delegate: 'GPU' },
        runningMode: 'VIDEO',
        // 2 faces is enough to flag "another person in frame" without the cost
        // of tracking a crowd.
        numFaces: enableMultiFace ? 2 : 1,
        // Require a confident detection so low-confidence blobs don't register
        // as a second face (a key source of multi-face false positives).
        ...(MIN_FACE_DETECTION_CONFIDENCE != null
          ? { minFaceDetectionConfidence: MIN_FACE_DETECTION_CONFIDENCE }
          : {}),
        // Blendshapes give per-eye look direction, so we catch the candidate
        // glancing left/right/up/down with their EYES even when the head stays
        // forward — head-turn landmarks alone miss that.
        outputFaceBlendshapes: true,
      })
    } catch (e) {
      report({
        kind: 'detection_unsupported',
        severity: 'info',
        detail: `Gaze model could not initialize: ${errorText(e)}`,
      })
      return
    }
    if (stopped || isDisposed()) return stop()

    video = document.createElement('video')
    video.muted = true
    video.playsInline = true
    video.srcObject = new MediaStream(stream.getVideoTracks())
    video.style.display = 'none'
    document.body.appendChild(video)
    try {
      await video.play()
    } catch {
      /* autoplay of a muted offscreen video is allowed; ignore */
    }

    timer = setInterval(() => {
      if (stopped || isDisposed() || !video || video.readyState < 2) return
      let result
      try {
        result = landmarker.detectForVideo(video, performance.now())
      } catch {
        return
      }
      onSample(result, Date.now())
    }, intervalMs)
  })()

  return stop
}

// Loads a lightweight COCO object detector lazily and runs it on the camera
// stream; `onSample(hasPhone, now)` gets whether a "cell phone" is in frame
// (the hook turns it into phone_detected episodes). Separate model/loop from
// the face detector. Returns a cleanup function; degrades gracefully if
// MediaPipe / the model can't load.
function startObjectDetection({
  getStream,
  intervalMs,
  scoreThreshold,
  onSample,
  report,
  isDisposed,
}) {
  let detector = null
  let video = null
  let timer = null
  let stopped = false

  const stop = () => {
    stopped = true
    if (timer) clearInterval(timer)
    timer = null
    try {
      detector?.close?.()
    } catch {
      /* noop */
    }
    if (video) {
      video.srcObject = null
      video.remove()
      video = null
    }
  }

  ;(async () => {
    let stream = getStream()
    if (!stream) {
      await new Promise((r) => setTimeout(r, 800))
      stream = getStream()
    }
    if (!stream || stopped || isDisposed()) return

    let ObjectDetector, FilesetResolver
    try {
      ({ ObjectDetector, FilesetResolver } = await import('@mediapipe/tasks-vision'))
    } catch (e) {
      report({
        kind: 'detection_unsupported',
        severity: 'info',
        detail: `Phone detection unavailable (MediaPipe failed to load): ${errorText(e)}`,
      })
      return
    }

    try {
      const fileset = await FilesetResolver.forVisionTasks(WASM_BASE)
      detector = await ObjectDetector.createFromOptions(fileset, {
        baseOptions: { modelAssetPath: OBJECT_MODEL_URL, delegate: 'GPU' },
        runningMode: 'VIDEO',
        scoreThreshold,
        maxResults: 5,
      })
    } catch (e) {
      report({
        kind: 'detection_unsupported',
        severity: 'info',
        detail: `Phone detector could not initialize: ${errorText(e)}`,
      })
      return
    }
    if (stopped || isDisposed()) return stop()

    video = document.createElement('video')
    video.muted = true
    video.playsInline = true
    video.srcObject = new MediaStream(stream.getVideoTracks())
    video.style.display = 'none'
    document.body.appendChild(video)
    try {
      await video.play()
    } catch {
      /* autoplay of a muted offscreen video is allowed; ignore */
    }

    timer = setInterval(() => {
      if (stopped || isDisposed() || !video || video.readyState < 2) return
      let result
      try {
        result = detector.detectForVideo(video, performance.now())
      } catch {
        return
      }
      // Count a detection as a phone only when the detector's DOMINANT (top-
      // scoring) label for that box is a phone — not just any weak secondary
      // guess. COCO's only "phone" class is "cell phone"; other smart devices
      // (laptop, tv, remote, keyboard, monitor) carry their own labels, so this
      // never fires on them. Guarding on the top category stops a box the model
      // mainly reads as another device, with a faint "cell phone" runner-up,
      // from tripping a false alarm. Substring match keeps it resilient to minor
      // label-spelling changes across model versions.
      const hasPhone = (result?.detections ?? []).some((d) => {
        const cats = d.categories ?? []
        if (!cats.length) return false
        const top = cats.reduce((best, c) => (c.score > best.score ? c : best))
        return (
          top.score >= scoreThreshold &&
          (top.categoryName || '').toLowerCase().includes('phone')
        )
      })
      onSample(hasPhone, Date.now())
    }, intervalMs)
  })()

  return stop
}

// Eye-gaze blendshape scores above this mean the eyes are pointed off-screen.
// Tuned LOOSE on purpose: the camera usually sits at the top of the screen, so
// simply reading the question/code lower on the SAME screen reads as a mild
// down/side glance. These thresholds only trip on a clear, deliberate look away
// from the screen — not normal on-screen reading — to cut false positives.
const EYE_LOOK_H_THRESHOLD = PROCTORING.eye_look_h_threshold
const EYE_LOOK_V_THRESHOLD = PROCTORING.eye_look_v_threshold

// Count the faces large enough to be a real person sitting in the room. Each
// MediaPipe face is a set of normalized landmarks; we take its horizontal span
// (maxX - minX) as the face width relative to the frame. A second face whose
// width is below `minWidthRatio` is treated as background noise (a poster,
// photo, or reflection) and ignored — that is the main source of multi-face
// false positives. With minWidthRatio = 0 the filter is off (every face counts).
function significantFaceCount(result, minWidthRatio) {
  const faces = result?.faceLandmarks ?? []
  if (!minWidthRatio) return faces.length
  let n = 0
  for (const lm of faces) {
    let minX = 1
    let maxX = 0
    for (const p of lm) {
      if (p.x < minX) minX = p.x
      if (p.x > maxX) maxX = p.x
    }
    if (maxX - minX >= minWidthRatio) n += 1
  }
  return n
}

// True when no face is visible, the EYES are pointed away (blendshapes), or the
// head is turned off-center (silhouette landmarks). Catches both glancing with
// the eyes and turning the head.
function isLookingAway(result) {
  const faces = result?.faceLandmarks
  if (!faces || faces.length === 0) return true // no face → looking away

  // 1) Eye gaze direction (head can stay forward). MediaPipe gives a per-eye
  //    look score in [0,1]; a clear glance to the side/up/down scores high.
  const cats = result.faceBlendshapes?.[0]?.categories
  if (cats && cats.length) {
    const score = (name) =>
      cats.find((c) => c.categoryName === name)?.score ?? 0
    const lookH = Math.max(
      score('eyeLookOutLeft'),
      score('eyeLookInLeft'),
      score('eyeLookOutRight'),
      score('eyeLookInRight'),
    )
    const lookV = Math.max(
      score('eyeLookUpLeft'),
      score('eyeLookUpRight'),
      score('eyeLookDownLeft'),
      score('eyeLookDownRight'),
    )
    if (lookH > EYE_LOOK_H_THRESHOLD || lookV > EYE_LOOK_V_THRESHOLD) return true
  }

  // 2) Head turn via face-silhouette landmarks (tightened thresholds).
  const lm = faces[0]
  const nose = lm[1]
  const left = lm[234]
  const right = lm[454]
  const top = lm[10]
  const bottom = lm[152]
  if (!nose || !left || !right || !top || !bottom) return false

  const hSpan = right.x - left.x
  const vSpan = bottom.y - top.y
  if (hSpan <= 0 || vSpan <= 0) return false

  const hRatio = (nose.x - left.x) / hSpan // ~0.5 when facing forward
  const vRatio = (nose.y - top.y) / vSpan // ~0.5..0.6 when facing forward
  // Widened from 0.4/0.6 and 0.34/0.74: a candidate glancing down at the screen
  // or shifting slightly in their seat should not register as "turned away".
  // Only a pronounced head turn off-center trips this.
  return hRatio < 0.3 || hRatio > 0.7 || vRatio < 0.24 || vRatio > 0.84
}
