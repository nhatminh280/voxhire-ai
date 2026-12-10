// Eye direction from MediaPipe FaceLandmarker, ported from the server check (ai-services/app/proctor/video/features.py
// `eye_gaze`) so the browser and the server measure the same thing. Pure functions; no DOM.
//
// eyeH / eyeV are -1..1: a 50/50 mix of the iris position (landmarks 468 / 473 against the eye corners) and the
// eyeLook* blendshapes, each first put on a -1..1 scale. eyeH > 0: toward image right; eyeV > 0: up.

export const EYE_LIMIT = 0.25 // |eye - baseline| above this is "eyes away" (OEP cross-validation 04/12; the server uses 0.4)

const MIN_LID_OPEN = 0.15 // lid gap / eye width below this: eye closed, no vertical iris offset
const IRIS_H_FULL = 0.5 // typical full-turn iris travel, in half eye widths
const IRIS_V_FULL = 0.3
const BLEND_FULL = 0.8 // eyeLook* difference that stands for a full turn
const IRIS_WEIGHT = 0.5
// 478-point mesh: the subject's right eye is on the image left
const RIGHT = { outer: 33, inner: 133, upper: 159, lower: 145, iris: 468 }
const LEFT = { inner: 362, outer: 263, upper: 386, lower: 374, iris: 473 }

const clamp = (v) => Math.max(-1, Math.min(1, v))
const mean = (vals) => {
  const xs = vals.filter((v) => v != null)
  return xs.length ? xs.reduce((s, v) => s + v, 0) / xs.length : null
}

function irisOffsets(pts, width, height, idx) {
  const xy = (name) => [pts[idx[name]].x * width, pts[idx[name]].y * height]
  const [a, b] = idx === RIGHT ? [xy('outer'), xy('inner')] : [xy('inner'), xy('outer')] // a = image-left corner
  const axis = [b[0] - a[0], b[1] - a[1]]
  const eyeW = Math.hypot(axis[0], axis[1])
  if (eyeW < 1e-6) return [null, null]
  const ux = [axis[0] / eyeW, axis[1] / eyeW]
  let up = [ux[1], -ux[0]] // perpendicular to the corner line; image y grows downward
  if (up[1] > 0) up = [-up[0], -up[1]]
  const iris = xy('iris')
  const delta = [iris[0] - (a[0] + b[0]) / 2, iris[1] - (a[1] + b[1]) / 2]
  const h = (delta[0] * ux[0] + delta[1] * ux[1]) / (eyeW / 2) / IRIS_H_FULL
  const lid = Math.hypot(xy('upper')[0] - xy('lower')[0], xy('upper')[1] - xy('lower')[1])
  const v = lid / eyeW >= MIN_LID_OPEN ? clamp((delta[0] * up[0] + delta[1] * up[1]) / (eyeW / 2) / IRIS_V_FULL) : null
  return [clamp(h), v]
}

function blend(bs, names) {
  const vals = names.filter(([n]) => n in bs).map(([n, sign]) => sign * bs[n])
  return vals.length ? vals.reduce((s, v) => s + v, 0) : null
}

/** {name: score} from a FaceLandmarker blendshape result (`res.faceBlendshapes[i].categories`). */
export function blendshapeMap(categories) {
  const out = {}
  for (const c of categories || []) if (c.categoryName) out[c.categoryName] = c.score
  return out
}

/** [eyeH, eyeV] (each -1..1 or null) from the 478 landmarks (normalised x/y), the blendshape map and the frame size. */
export function eyeGaze(points, blendshapes, width, height) {
  let irisH = null
  let irisV = null
  if (points && points.length >= 478) {
    const [rh, rv] = irisOffsets(points, width, height, RIGHT)
    const [lh, lv] = irisOffsets(points, width, height, LEFT)
    irisH = mean([rh, lh])
    irisV = mean([rv, lv])
  }
  const bs = blendshapes || {}
  let bsH = mean([blend(bs, [['eyeLookOutLeft', 1], ['eyeLookInLeft', -1]]), blend(bs, [['eyeLookInRight', 1], ['eyeLookOutRight', -1]])])
  let bsV = mean([blend(bs, [['eyeLookUpLeft', 1], ['eyeLookDownLeft', -1]]), blend(bs, [['eyeLookUpRight', 1], ['eyeLookDownRight', -1]])])
  if (bsH != null) bsH = clamp(bsH / BLEND_FULL)
  if (bsV != null) bsV = clamp(bsV / BLEND_FULL)
  const combine = (iris, b) => {
    if (iris == null) return b
    if (b == null) return iris
    return clamp(IRIS_WEIGHT * iris + (1 - IRIS_WEIGHT) * b)
  }
  return [combine(irisH, bsH), combine(irisV, bsV)]
}

/** True when either eye axis is more than `limit` away from its baseline (a missing axis is skipped). */
export function eyesAway(eyes, base, limit = EYE_LIMIT) {
  if (!eyes || !base) return false
  return [0, 1].some((i) => eyes[i] != null && base[i] != null && Math.abs(eyes[i] - base[i]) > limit)
}
