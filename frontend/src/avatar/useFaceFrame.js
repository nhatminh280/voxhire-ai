// One animation-frame loop per face: reads the meter, advances the brain, hands the pose to `draw`.
// Nothing here touches React state, so a running face causes no re-render. `window.__avatarStats` (set by the
// measuring script only) collects the time spent in this loop.
import { useEffect, useRef } from 'react'
import { createBrain } from './brain.js'

export function useFaceFrame({ meter, state, listen }, draw) {
  const live = useRef({})
  live.current = { state, listen, draw }
  useEffect(() => {
    const brain = createBrain()
    let raf = 0
    let last = performance.now()
    const tick = (now) => {
      raf = requestAnimationFrame(tick)
      const t0 = performance.now()
      const dt = (now - last) / 1000
      last = now
      const { state: s, listen: l, draw: d } = live.current
      const level = meter ? meter.read(now) : 0
      d(brain.update(dt, { state: s, level, tone: meter ? meter.tone : 0.5, listenLevel: l }))
      const st = window.__avatarStats
      if (st) { st.frames++; st.ms += performance.now() - t0 }
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [meter])
}
