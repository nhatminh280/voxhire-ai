// A flat SVG robot in a dark navy blazer: calm, geometric, trustworthy. One <svg> redrawn every frame by setting attributes
// (no React re-render). Every part is placed with explicit numeric transforms (translate / rotate / scale about a stated point),
// so a head tilt can never detach a part. One colour carries the state (--c: idle teal-slate, speaking emerald, listening
// amber, thinking indigo) and is shared by the eyes, brows, mouth, ear-cups, antenna, tie, halo and thought dots; it changes
// with a 300 ms CSS transition. Listening adds pulse rings round the ear-cups, speaking adds sound arcs; both are CSS
// animations on transform and opacity only, and switched off for prefers-reduced-motion.
import { useRef } from 'react'
import { useFaceFrame } from './useFaceFrame.js'

const set = (el, k, v) => el.setAttribute(k, v)
const f = (x) => x.toFixed(2)
const clamp01 = (x) => Math.max(0, Math.min(1, x))
const L1 = 32 // upper arm
const L2 = 30 // forearm
const NECK = 70 // neck base to the centre of the head

// A sleeve as one soft shape along shoulder S -> elbow E -> wrist H, tapering from w0 to w1, with the elbow's corner rounded so a
// tight fold does not pinch. It comes back in two parts split at the elbow: the upper arm is drawn behind the jacket (the sleeve
// comes out of the armhole, the jacket's outline stays whole) and the forearm in front of it. Each part has a closed fill and two
// open inked sides, with no outline across the ends.
function sleeve(S, E, H, w0, w1) {
  const u1 = [E[0] - S[0], E[1] - S[1]]
  const u2 = [H[0] - E[0], H[1] - E[1]]
  const l1 = Math.hypot(...u1) || 1
  const l2 = Math.hypot(...u2) || 1
  const r = Math.min(15, l1 / 2, l2 / 2)
  const A = [E[0] - (u1[0] / l1) * r, E[1] - (u1[1] / l1) * r]
  const B = [E[0] + (u2[0] / l2) * r, E[1] + (u2[1] / l2) * r]
  const pts = []
  for (let i = 0; i <= 3; i++) pts.push([S[0] + (A[0] - S[0]) * (i / 3), S[1] + (A[1] - S[1]) * (i / 3)])
  for (let i = 1; i <= 5; i++) { // the rounded elbow: a quadratic curve A -> B with E as its control point
    const t = i / 6
    const q = 1 - t
    pts.push([q * q * A[0] + 2 * q * t * E[0] + t * t * B[0], q * q * A[1] + 2 * q * t * E[1] + t * t * B[1]])
  }
  for (let i = 0; i <= 3; i++) pts.push([B[0] + (H[0] - B[0]) * (i / 3), B[1] + (H[1] - B[1]) * (i / 3)])
  const last = pts.length - 1
  const Ls = []
  const Rs = []
  pts.forEach((p, i) => {
    const a0 = pts[Math.max(0, i - 1)]
    const a1 = pts[Math.min(last, i + 1)]
    const tx = a1[0] - a0[0]
    const ty = a1[1] - a0[1]
    const len = Math.hypot(tx, ty) || 1
    const w = (w0 + (w1 - w0) * (i / last)) / 2
    Ls.push([p[0] + (-ty / len) * w, p[1] + (tx / len) * w])
    Rs.push([p[0] - (-ty / len) * w, p[1] - (tx / len) * w])
  })
  const xy = (p) => `${p[0].toFixed(1)} ${p[1].toFixed(1)}`
  const open = (arr, a, b) => arr.slice(a, b + 1).map((p, i) => `${i ? 'L' : 'M'} ${xy(p)}`).join(' ')
  const closed = (a, b) => `${open(Ls, a, b)} ${Rs.slice(a, b + 1).reverse().map((p) => `L ${xy(p)}`).join(' ')} Z`
  const k = 6 // the elbow
  return {
    upper: { fill: closed(0, k), left: open(Ls, 0, k), right: open(Rs, 0, k) },
    lower: { fill: closed(k - 1, last), left: open(Ls, k, last), right: open(Rs, k, last) },
  }
}

// Two-bone arm: where the elbow and the hand go to reach T from the shoulder S. The elbow bends away from the body; with `low`
// (0..1) it moves to the lower of the two solutions instead, an elbow that drops forward when the hand is raised to the chin.
function reach(S, T, side, low = 0) {
  const dx = T[0] - S[0]
  const dy = T[1] - S[1]
  const d = Math.hypot(dx, dy) || 0.001
  const dd = Math.min(Math.max(d, Math.abs(L1 - L2) + 1), L1 + L2 - 0.5)
  const ux = dx / d
  const uy = dy / d
  const a = (L1 * L1 - L2 * L2 + dd * dd) / (2 * dd)
  const h = Math.sqrt(Math.max(0, L1 * L1 - a * a))
  const px = S[0] + ux * a
  const py = S[1] + uy * a
  const e1 = [px - uy * h, py + ux * h]
  const e2 = [px + uy * h, py - ux * h]
  const out = (e1[0] - S[0]) * side > (e2[0] - S[0]) * side ? e1 : e2
  const down = e1[1] > e2[1] ? e1 : e2
  return { E: [out[0] + (down[0] - out[0]) * low, out[1] + (down[1] - out[1]) * low], H: [S[0] + ux * dd, S[1] + uy * dd] }
}

const COLORS = { idle: '#7FC8B8', speaking: '#00E599', listening: '#F5A524', thinking: '#7C9BFF' }
const BAR_W = [0.6, 0.85, 1, 0.85, 0.6] // the centre of the mouth opens most
const DOTS = [[186, 62, 4], [198, 48, 5.5], [214, 30, 7.5]] // thought dots: above the top right of the head

export default function Face2D({ meter, state, listen }) {
  const r = useRef({})
  const lag = useRef({ L: { a: null, v: 0, h: 0, hv: 0 }, R: { a: null, v: 0, h: 0, hv: 0 } }) // forearm angle springs: the forearm trails the upper arm
  const ref = (k) => (el) => { r.current[k] = el }

  useFaceFrame({ meter, state, listen }, (p) => {
    const n = r.current
    if (!n.head) return
    const fy = p.float * 3
    set(n.shadow, 'rx', f(38 - p.float * 2))
    set(n.halo, 'r', f(100 + p.voice * 16))
    set(n.halo, 'opacity', f(0.07 + 0.26 * p.voice))
    const sx = 120 + p.sway * 8
    const sy = 210 + fy * 0.6
    const breath = 1 + 0.012 * Math.sin(p.time * 1.9)
    set(n.torso, 'transform', `translate(${f(sx)} ${f(sy + 52)}) scale(1 ${f(breath)}) translate(0 -52)`)
    // the head hangs on the neck: it turns about the base of the neck, which stretches a little when the head swings fast
    const ns = 1 + Math.min(0.14, Math.abs(p.tiltV) * 0.06)
    set(n.neck, 'transform', `translate(${f(sx)} ${f(186 + fy * 0.6)}) scale(${f(1 / ns)} ${f(ns)})`)
    set(n.head, 'transform', `translate(${f(sx)} ${f(182 + fy + p.bob * 3 + p.nod * 7)}) rotate(${f(p.tilt * 57.3)}) scale(${f(1 + 0.018 * p.beat)} ${f(1 - 0.018 * p.beat)}) translate(0 ${-NECK})`)

    // arms: two bones. The hand goes where the pose says (reach() solves hand, then elbow); the forearm then trails it on a spring
    // and the hand trails the forearm on a softer one, so the wrist bends and settles instead of moving as one stiff piece
    for (const [side, k, x0, tx, ty] of [[-1, 'L', sx - 47, sx - 66 + p.handLX, sy + 29 + p.handLY], [1, 'R', sx + 47, sx + 66 + p.handRX, sy + 29 + p.handRY]]) {
      const S = [x0, sy - 6]
      const { E, H } = reach(S, [tx, ty], side, k === 'L' ? p.chinHand : 0)
      const want = Math.atan2(H[1] - E[1], H[0] - E[0])
      const st = lag.current[k]
      if (st.a == null) { st.a = want; st.h = want }
      const dtc = Math.min(0.05, p.dt)
      const wrap = (v) => Math.atan2(Math.sin(v), Math.cos(v))
      st.v += (90 * wrap(want - st.a) - 13 * st.v) * dtc
      st.a += st.v * dtc
      st.hv += (60 * wrap(st.a - st.h) - 11 * st.hv) * dtc
      st.h += st.hv * dtc
      const wx = E[0] + L2 * Math.cos(st.a)
      const wy = E[1] + L2 * Math.sin(st.a)
      const sl = sleeve(S, E, [wx, wy], 24, 15)
      for (const [part, o] of [['u', sl.upper], ['l', sl.lower]]) {
        set(n['armF' + part + k], 'd', o.fill)
        set(n['armL' + part + k], 'd', o.left)
        set(n['armR' + part + k], 'd', o.right)
      }
      const fa = f(st.a * 57.3 - 90)
      set(n['cuff' + k], 'transform', `translate(${f(wx)} ${f(wy)}) rotate(${fa})`)
      set(n['wrist' + k], 'transform', `translate(${f(wx)} ${f(wy)})`)
      set(n['hand' + k], 'transform', `translate(${f(wx + 11 * Math.cos(st.h))} ${f(wy + 11 * Math.sin(st.h))}) rotate(${f(st.h * 57.3 - 90)})`)
    }

    // antenna: a spring, so it overshoots when the head turns; the tip glows with the voice
    const ax = p.ant * 14
    set(n.stick, 'x2', f(ax))
    set(n.tip, 'cx', f(ax))
    set(n.glow, 'cx', f(ax))
    set(n.glow, 'r', f(8 + p.glow * 9))
    set(n.glow, 'opacity', f(0.1 + 0.4 * p.glow))
    // ear-cups slide out a little when it listens and light up with the voice
    set(n.earL, 'transform', `translate(${f(-88 - Math.max(0, p.earL) * 3)} 0)`)
    set(n.earR, 'transform', `translate(${f(88 + Math.max(0, p.earR) * 3)} 0)`)

    // eyes: two identical rounded shapes. They blink (scale about their own centre) and look around by moving as a pair
    const sy2 = Math.max(0.08, p.eyeScale * (1 - p.blink * 0.92))
    set(n.eyes, 'transform', `translate(${f(p.lookX * 5)} ${f(p.lookY * 4)})`)
    set(n.eyeL, 'transform', `translate(-30 -3) scale(${f(p.eyeScale)} ${f(sy2)})`)
    set(n.eyeR, 'transform', `translate(30 -3) scale(${f(p.eyeScale)} ${f(sy2)})`)

    // brows: symmetrical arches that rise and fall together
    const by = -32 - p.brow * 12
    const ba = 3 + 5 * Math.max(0, p.brow - 0.4)
    set(n.browL, 'transform', `translate(-30 ${f(by)}) rotate(${f(-ba)})`)
    set(n.browR, 'transform', `translate(30 ${f(by)}) rotate(${f(ba)})`)

    // mouth: a relaxed line-smile (idle, listening); a short, almost flat line while thinking; while speaking, five small rounded
    // bars like an audio meter, alive even in a pause and opening with the voice
    set(n.smile, 'opacity', f(1 - p.speakOn))
    set(n.smile, 'transform', `translate(0 30) scale(${f(p.width * (1 - 0.4 * p.hmm))} ${f((0.3 + p.smile * 0.9) * (1 - 0.8 * p.hmm))})`)
    set(n.mouthG, 'opacity', f(p.speakOn))
    for (let i = 0; i < 5; i++) {
      const w = BAR_W[i]
      const h = 5 + 2.5 * Math.sin(p.time * 5 + i * 1.1) ** 2 + p.mouth * 24 * w * (0.55 + 0.45 * Math.sin(p.time * 11 + i * 1.7))
      set(n['bar' + i], 'height', f(h))
      set(n['bar' + i], 'y', f(-h / 2))
    }

    // "..." above the head while thinking: staggered fade and swell
    for (let i = 0; i < 3; i++) {
      const pulse = Math.max(0, Math.sin(p.time * 4 - i * 1.1))
      set(n['dot' + i], 'opacity', f(p.think * (0.3 + 0.7 * pulse)))
      set(n['dot' + i], 'r', f(DOTS[i][2] * (0.8 + 0.3 * pulse)))
    }
  })

  const upper = (side) => (
    <g>
      <path ref={ref('armFu' + side)} className="f-armFill" />
      <path ref={ref('armLu' + side)} className="f-armSide" />
      <path ref={ref('armRu' + side)} className="f-armSide" />
    </g>
  )
  const arm = (side) => (
    <g>
      <path ref={ref('armFl' + side)} className="f-armFill" />
      <path ref={ref('armLl' + side)} className="f-armSide" />
      <path ref={ref('armRl' + side)} className="f-armSide" />
      <g ref={ref('cuff' + side)}><rect x="-10" y="-9" width="20" height="8" rx="3" className="f-shell f-ink-thin" /></g>
      <circle ref={ref('wrist' + side)} r="6.5" className="f-wrist" />
      <g ref={ref('hand' + side)}>
        <g>
          <ellipse cx={side === 'L' ? 9 : -9} cy="-5" rx="4.5" ry="7" transform={`rotate(${side === 'L' ? 28 : -28} ${side === 'L' ? 9 : -9} -5)`} className="f-shell f-ink-thin" />
          <circle r="12" className="f-shell f-ink" />
          <path d={side === 'L' ? 'M 3 2 L 3 8 M -3 3 L -3 8' : 'M -3 2 L -3 8 M 3 3 L 3 8'} className="f-toe" />
        </g>
      </g>
    </g>
  )

  // an ear-cup, with its listening pulse ring and its speaking sound arcs (CSS animations, see avatar.css)
  const ear = (side) => {
    const s = side === 'L' ? -1 : 1
    return (
      <g ref={ref('ear' + side)} transform={`translate(${s * 88} 0)`}>
        <rect className="f-ring" x="-9" y="-24" width="18" height="48" rx="9" />
        <rect className="f-c f-ink" x="-9" y="-24" width="18" height="48" rx="9" />
        <path className="f-wave" d={`M ${s * 17} -9 Q ${s * 23} 0 ${s * 17} 9`} />
        <path className="f-wave f-wave2" d={`M ${s * 24} -15 Q ${s * 32} 0 ${s * 24} 15`} />
      </g>
    )
  }

  return (
    <svg viewBox="0 0 240 270" className="face2d" data-state={state} style={{ '--c': COLORS[state] || COLORS.idle }} aria-hidden="true">
      <defs>
        <linearGradient id="af-visor" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#1B4670" /><stop offset="1" stopColor="#0C2440" /></linearGradient>
        <clipPath id="af-head"><rect x="-84" y="-68" width="168" height="136" rx="66" /></clipPath>
      </defs>
      <circle ref={ref('halo')} cx="120" cy="150" r="100" className="f-c" opacity="0.07" />
      <ellipse ref={ref('shadow')} cx="120" cy="262" rx="38" ry="6" fill="#000" opacity="0.3" />
      {upper('L')}
      {upper('R')}
      <g ref={ref('torso')} transform="translate(120 210)">
        <path d="M -22 -22 C -40 -22 -56 -16 -57 0 C -57 18 -46 34 -42 52 L 42 52 C 46 34 57 18 57 0 C 56 -16 40 -22 22 -22 Q 0 -14 -22 -22 Z" className="f-suit f-ink" />
        <path d="M -37 -19 Q -48 -4 -44 16 M 37 -19 Q 48 -4 44 16" className="f-seam" />
        <path d="M -16 -21 L 0 38 L 16 -21 Z" fill="#fff" className="f-ink-thin" />
        <path d="M -34 -15 L -13 -22 L 0 40 L -21 14 Z" className="f-lapel f-ink-thin" />
        <path d="M 34 -15 L 13 -22 L 0 40 L 21 14 Z" className="f-lapel f-ink-thin" />
        <path d="M -16 -23 L -30 -11 L -11 -7 Z M 16 -23 L 30 -11 L 11 -7 Z" fill="#fff" className="f-ink-thin" />
        <path d="M -5 -9 L 5 -9 L 8 27 L 0 37 L -8 27 Z" className="f-c f-ink-thin" />
        <rect x="-6.5" y="-15" width="13" height="10" rx="3" className="f-c f-ink-thin" />
      </g>
      <g ref={ref('neck')} transform="translate(120 186)">
        <rect x="-12" y="-8" width="24" height="24" rx="6" className="f-suit f-ink" />
        <path d="M -12 3 L 12 3 M -12 9 L 12 9" className="f-toe" />
      </g>
      <g ref={ref('head')} transform="translate(120 112)">
        <line ref={ref('stick')} x1="0" y1="-66" x2="0" y2="-88" className="f-stick" />
        <ellipse cx="0" cy="-66" rx="10" ry="4.5" className="f-suit f-ink-thin" />
        <circle ref={ref('glow')} cx="0" cy="-95" r="9" className="f-c" opacity="0.2" />
        <circle ref={ref('tip')} cx="0" cy="-95" r="7" className="f-c f-ink-thin" />
        {ear('L')}
        {ear('R')}
        <rect x="-84" y="-68" width="168" height="136" rx="66" className="f-shade" />
        <g clipPath="url(#af-head)"><rect x="-90" y="-74" width="168" height="136" rx="66" className="f-shell" /></g>
        <rect x="-84" y="-68" width="168" height="136" rx="66" fill="none" className="f-ink" />
        <path d="M -62 -52 Q -50 -64 -24 -66" fill="none" stroke="#fff" strokeWidth="5" strokeLinecap="round" opacity="0.9" />
        <rect x="-74" y="-56" width="148" height="112" rx="56" fill="url(#af-visor)" className="f-ink-thin" />
        <path d="M -52 -40 Q -44 -50 -22 -50 Q -36 -44 -44 -30 Z" fill="#fff" opacity="0.1" />
        <g ref={ref('eyes')}>
          {['L', 'R'].map((s) => (
            <g key={s} ref={ref('eye' + s)} transform={`translate(${s === 'L' ? -30 : 30} -3)`}>
              <rect x="-17" y="-21" width="34" height="42" rx="17" className="f-c" opacity="0.12" />
              <rect x="-12" y="-15" width="24" height="30" rx="12" className="f-c" />
            </g>
          ))}
        </g>
        <path ref={ref('browL')} d="M -10 2 Q 0 -3 10 2" className="f-brow" transform="translate(-30 -32)" />
        <path ref={ref('browR')} d="M -10 2 Q 0 -3 10 2" className="f-brow" transform="translate(30 -32)" />
        <path ref={ref('smile')} d="M -14 0 Q 0 9 14 0" className="f-line" transform="translate(0 30)" />
        <g ref={ref('mouthG')} transform="translate(0 30)" opacity="0">
          {[0, 1, 2, 3, 4].map((i) => <rect key={i} ref={ref('bar' + i)} x={(i - 2) * 9 - 2.2} y="-3" width="4.4" height="6" rx="2.2" className="f-c" />)}
        </g>
      </g>
      {arm('L')}
      {arm('R')}
      {DOTS.map(([x, y, rr], i) => <circle key={i} ref={ref('dot' + i)} cx={x} cy={y} r={rr} className="f-c" opacity="0" />)}
    </svg>
  )
}
