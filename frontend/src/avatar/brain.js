// What the face does, shared by the 2D and the 3D face so that a comparison between them is about drawing cost only.
// Layers, as the references for friendly characters advise: eyes (blink, look, squint), brows, mouth (open + vowel shape),
// head (tilt, nod, float), body (torso sways a beat behind the head, paws gesture), ears and tail (ears perk, droop and flick;
// the tail wags on a spring, `ant`), all from a few inputs:
// the state (speaking / listening / thinking / idle), the loudness and tone of the AI's voice, the candidate's mic level.
const clamp01 = (x) => Math.max(0, Math.min(1, x))
const ease = (cur, target, dt, tau) => cur + (target - cur) * (1 - Math.exp(-dt / tau))
const rand = (a, b) => a + Math.random() * (b - a)
const REST_L = [-66, 29] // where the hands hang, relative to the torso centre
const REST_R = [66, 29]
const LOOK = { speaking: [0.35, 0.2, 1.5, 3.5], listening: [0.12, 0.08, 2, 4], idle: [0.4, 0.25, 1.5, 3.5] }

export function createBrain() {
  const calm = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches ? 0.25 : 1
  const pose = {
    mouth: 0, width: 1, smile: 0.5, blink: 0, squint: 0, brow: 0.1, browAsym: 0, lookX: 0, lookY: 0,
    tilt: 0, bob: 0, nod: 0, float: 0, sway: 0, ant: 0, eyeScale: 1, glow: 0.3, listen: 0, beat: 0,
    handLX: 0, handLY: 0, handRX: 0, handRY: 0, earL: 0, earR: 0, tail: 0, voice: 0, dt: 0.016, tiltV: 0, squintAsym: 0, lidTopL: 0, lidTopR: 0, hmm: 0, speakOn: 0, chinHand: 0, think: 0, time: 0,
  }
  const vel = { earL: 0, earR: 0, tilt: 0 }
  // under-damped spring (damping ratio c / (2 sqrt k) is about 0.4 to 0.5): overshoots a little, then settles
  const spring = (key, target, dt, k = 220, c = 14) => { vel[key] += (k * (target - pose[key]) - c * vel[key]) * dt; pose[key] += vel[key] * dt }
  let t = 0
  let nextBlink = 1.5
  let blinkAt = -1
  let again = false
  let nextLook = 1
  let tx = 0
  let ty = 0
  let avg = 0 // slow loudness, to spot a stressed syllable
  let nodAt = -1
  let nextNod = 4
  let antV = 0
  let nextFlick = 5
  let flick = 0
  let flickSide = 0

  return {
    pose,
    update(dt, { state, level, tone = 0.5, listenLevel }) {
      dt = Math.min(0.1, dt)
      t += dt
      const speaking = state === 'speaking'
      const listening = state === 'listening'
      const thinking = state === 'thinking'

      // eyes
      if (blinkAt < 0 && t >= nextBlink) { blinkAt = 0; again = !again && Math.random() < 0.15 }
      if (blinkAt >= 0) {
        blinkAt += dt
        pose.blink = blinkAt < 0.07 ? blinkAt / 0.07 : blinkAt < 0.1 ? 1 : Math.max(0, 1 - (blinkAt - 0.1) / 0.12) // close fast, hold, open slower
        if (blinkAt >= 0.22) { pose.blink = 0; blinkAt = -1; nextBlink = t + (again ? 0.1 : rand(3, 5)) }
      }
      if (t >= nextLook) {
        const [rx, ry, lo, hi] = LOOK[state] || LOOK.idle
        tx = thinking ? 0.55 + rand(-0.05, 0.05) : rand(-rx, rx) * calm
        ty = thinking ? -0.65 : rand(-ry, ry) * calm
        nextLook = t + rand(lo, hi)
      }
      pose.lookX = ease(pose.lookX, tx, dt, 0.12)
      pose.lookY = ease(pose.lookY, ty, dt, 0.12)

      // a stressed syllable: loudness jumps over its recent average
      pose.beat *= Math.exp(-dt / 0.25)
      if (speaking && level > avg + 0.22 && pose.beat < 0.3) pose.beat = 1
      avg = ease(avg, level, dt, 0.3)

      // listening: a small nod every few seconds
      if (listening && nodAt < 0 && t >= nextNod) nodAt = 0
      if (nodAt >= 0) {
        nodAt += dt
        pose.nod = nodAt < 0.6 ? Math.sin((nodAt / 0.6) * Math.PI) : 0
        if (nodAt >= 0.6) { nodAt = -1; nextNod = t + rand(3.5, 6.5) }
      }
      if (!listening && nodAt < 0) pose.nod = 0

      // head and body
      const tilt = listening ? 0.1 + 0.04 * listenLevel : thinking ? -0.09 : Math.sin(t * (speaking ? 1.7 : 0.9)) * (speaking ? 0.03 * (0.3 + level) : 0.02)
      spring('tilt', tilt * calm, dt, 110, 9) // the head swings on the neck and settles, it does not glide
      pose.tiltV = vel.tilt
      pose.dt = dt
      pose.bob = ease(pose.bob, (Math.sin(t * 1.9) * 0.5 + (speaking ? level * 0.8 : 0)) * calm, dt, 0.1)
      pose.float = Math.sin(t * 1.3) * calm
      pose.sway = 0 // the torso and arms stay put: only the head tilts (about the base of the neck)
      const antTarget = -pose.tilt * 2 - pose.lookX * 0.3 // antenna: an under-damped spring, it overshoots and settles
      antV += (90 * (antTarget - pose.ant) - 7 * antV) * dt
      pose.ant = Math.max(-1.2, Math.min(1.2, pose.ant + antV * dt))

      // mouth: opening follows loudness; the vowel shape follows the voice's tone (dark = round, bright = wide)
      const open = speaking ? clamp01(level * 1.2) : 0
      const wide = tone < 0.35 ? 0.75 : tone > 0.65 ? 1.3 : 1
      pose.mouth = speaking ? open * (wide > 1.1 ? 0.8 : 1) : ease(pose.mouth, 0, dt, 0.08)
      pose.width = ease(pose.width, speaking ? wide : 1, dt, 0.05)

      // expression: idle = relaxed and ready; speaking = engaged, brows lifting on stressed words; listening = attentive, a soft
      // smile and a head tilt; thinking = a glance up and to the side, brows raised together, a small neutral mouth
      pose.time = t
      // calm, symmetrical faces: eyes always open and identical; the state shows in brows, mouth, gaze, tilt and colour
      pose.smile = ease(pose.smile, speaking ? 0.55 : listening ? 0.6 : thinking ? 0.1 : 0.45, dt, 0.2)
      pose.squint = ease(pose.squint, 0, dt, 0.12)
      pose.squintAsym = ease(pose.squintAsym, 0, dt, 0.15)
      pose.lidTopR = ease(pose.lidTopR, 0, dt, 0.15)
      pose.lidTopL = ease(pose.lidTopL, 0, dt, 0.15)
      pose.brow = ease(pose.brow, speaking ? 0.2 + 0.5 * pose.beat : listening ? 0.3 + 0.2 * listenLevel : thinking ? 0.5 : 0.15, dt, 0.1)
      pose.browAsym = ease(pose.browAsym, 0, dt, 0.15)
      pose.eyeScale = ease(pose.eyeScale, listening ? 1.04 : 1, dt, 0.15)
      pose.hmm = ease(pose.hmm, thinking ? 1 : 0, dt, 0.2)
      pose.speakOn = ease(pose.speakOn, speaking ? 1 : 0, dt, 0.08)
      pose.think = ease(pose.think, thinking ? 1 : 0, dt, 0.15)
      pose.listen = ease(pose.listen, listening ? 1 : 0, dt, 0.15)
      const glow = speaking ? 0.45 + 0.55 * level : listening ? 0.35 + 0.65 * listenLevel : thinking ? 0.5 + 0.5 * Math.sin(t * 4) : 0.3
      pose.glow = ease(pose.glow, glow, dt, 0.1)

      // hands: clasped in front (a calm, professional pose); on a stressed word they lift a touch. Thinking: the screen-left hand
      // supports the chin, its elbow brought up and forward, and the other hand comes under that elbow to hold it
      const fid = Math.sin(t * 1.7) * 1.5
      const lift = speaking ? pose.beat * 3 : 0
      const chin = thinking && calm === 1
      pose.chinHand = ease(pose.chinHand, chin ? 1 : 0, dt, 0.25)
      const L = chin ? [-24, -16] : [-9 + fid, 31 - lift]
      const R = chin ? [-14, 22] : [9 - fid, 31 - lift]
      const rate = chin ? 0.22 : 0.14
      pose.handLX = ease(pose.handLX, L[0] - REST_L[0], dt, rate)
      pose.handLY = ease(pose.handLY, L[1] - REST_L[1], dt, rate)
      pose.handRX = ease(pose.handRX, R[0] - REST_R[0], dt, rate)
      pose.handRY = ease(pose.handRY, R[1] - REST_R[1], dt, rate)

      // ears: perked while listening, one up and one down while thinking, a bounce on stress, an occasional flick
      if (t >= nextFlick) { flick = 1; flickSide = Math.random() < 0.5 ? -1 : 1; nextFlick = t + rand(4, 9) }
      flick *= Math.exp(-dt / 0.18)
      const earBase = listening ? 0.8 + 0.2 * listenLevel : thinking ? 0.1 : speaking ? 0.1 : 0
      spring('earL', earBase + pose.beat * 0.25 + (thinking ? 0.45 : 0) - (flickSide < 0 ? flick * 0.7 : 0), dt)
      spring('earR', earBase + pose.beat * 0.25 - (thinking ? 0.5 : 0) - (flickSide > 0 ? flick * 0.7 : 0), dt)
      pose.voice = ease(pose.voice, speaking ? level : listening ? listenLevel * 0.8 : 0, dt, 0.08)
      pose.tail = Math.sin(t * 2.2) * (speaking ? 0.6 : listening ? 0.12 : thinking ? 0.05 : 0.3) * calm
      return pose
    },
  }
}
