import { useEffect, useState } from 'react'
import { problemLabels } from '@/constants/problems.js'
import { secondsLeft } from '@/utils/roomMessages.js'

// Multi-problem coding part (D2, issue #7 — F4 / F5): the header above the
// open problem's editor — "Bài i/N", the countdown to the SERVER deadline,
// and, once the problem is submitted, the line telling the candidate the
// interviewer is now asking about their solution. The next problem only
// opens when the Orchestrator sends ui:problem; there is no way back.

function fmt(secs) {
  const m = Math.floor(secs / 60)
  const s = secs % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

// Seconds left, refreshed once a second. setState only runs inside timer
// callbacks (never synchronously in the effect body, never during render —
// the clock read lives in secondsLeft, called from the callbacks).
function useSecondsLeft(state) {
  const [left, setLeft] = useState(null)
  useEffect(() => {
    if (!state || state.deadline === null) return undefined
    const tick = () => setLeft(secondsLeft(state))
    const first = setTimeout(tick, 0)
    const id = setInterval(tick, 1000)
    return () => {
      clearTimeout(first)
      clearInterval(id)
    }
  }, [state])
  return state && state.deadline !== null ? left : null
}

export default function MultiProblemFrame({ state, language, children }) {
  const t = problemLabels(language)
  const left = useSecondsLeft(state)
  const submitted = state.submitted.includes(state.index)
  // F5: the timer recolors on ui:timer_warning (2' left) — no sound.
  let timerColor = 'var(--color-text)'
  if (left === 0) timerColor = '#ff6b6b'
  else if (state.warn) timerColor = '#ffd166'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', width: '100%', overflow: 'hidden' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 16,
          padding: '8px 16px',
          borderBottom: '1px solid var(--color-border)',
          background: 'var(--color-surface)',
          flexShrink: 0,
        }}
      >
        <span style={{ fontSize: 14, fontWeight: 700, color: 'var(--color-text)' }}>
          {t.problem(state.index + 1, state.total)}
        </span>
        {submitted && (
          <span style={{ fontSize: 12, color: 'var(--color-accent)' }}>{t.asking}</span>
        )}
        {left !== null && (
          <span
            role="timer"
            aria-label={t.timeLeft}
            style={{
              marginLeft: 'auto',
              fontFamily: 'monospace',
              fontSize: 15,
              fontWeight: 700,
              color: timerColor,
            }}
          >
            {fmt(left)}
          </span>
        )}
      </div>
      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>{children}</div>
    </div>
  )
}
