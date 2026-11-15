import { useEffect, useRef, useState } from 'react'
import { formatClock, testSecondsLeft } from '@/utils/sessionFlow.js'

// Pieces of the candidate room for a session run from its snapshot (task
// 3.17b): the pause screen, a line shown as text when its audio failed, the
// OA countdown and the AI-led "Done" button.

const overlayStyle = {
  position: 'fixed', inset: 0, zIndex: 60, display: 'flex', alignItems: 'center',
  justifyContent: 'center', background: 'rgba(8,10,16,0.78)', padding: 24,
}

export function PausedOverlay({ title, body, continueLabel, onContinue }) {
  const [busy, setBusy] = useState(false)
  async function cont() {
    setBusy(true)
    try { await onContinue?.() } catch { /* still paused: the screen stays */ }
    setBusy(false)
  }
  return (
    <div role="alertdialog" aria-live="assertive" style={overlayStyle}>
      <div style={{ maxWidth: 420, textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="spinner" aria-hidden="true" style={{ margin: '0 auto' }} />
        <p style={{ margin: 0, fontSize: 16, fontWeight: 600, color: '#fbbf24' }}>{title}</p>
        <p style={{ margin: 0, fontSize: 13.5, color: 'var(--color-muted)', lineHeight: 1.6 }}>{body}</p>
        {onContinue && (
          <button className="btn btn--primary" style={{ margin: '0 auto' }} disabled={busy} onClick={cont}>
            {continueLabel}
          </button>
        )}
      </div>
    </div>
  )
}

export function ShownText({ title, text, dismissLabel, onDismiss }) {
  return (
    <div role="status" style={{
      position: 'fixed', left: '50%', bottom: 96, transform: 'translateX(-50%)', zIndex: 50,
      maxWidth: 560, width: 'calc(100% - 32px)', background: 'var(--color-surface, #151922)',
      border: '1px solid rgba(251,191,36,0.4)', borderRadius: 12, padding: '14px 16px',
    }}>
      <p style={{ margin: '0 0 6px', fontSize: 12, color: '#fbbf24' }}>{title}</p>
      <p style={{ margin: 0, fontSize: 15, lineHeight: 1.6 }}>{text}</p>
      <button className="btn btn--ghost" style={{ marginTop: 10 }} onClick={onDismiss}>
        {dismissLabel}
      </button>
    </div>
  )
}

// The OA phase's time left (server clock); calls onTimeUp once at zero.
export function TestTimer({ test, label, timeUpText, onTimeUp }) {
  const [, tick] = useState(0)
  const firedRef = useRef(null)
  const left = testSecondsLeft(test)
  useEffect(() => {
    if (left === null) return undefined
    const id = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(id)
  }, [left === null]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (left === 0 && firedRef.current !== test?.phaseId) {
      firedRef.current = test?.phaseId
      onTimeUp?.()
    }
  }, [left, test?.phaseId, onTimeUp])
  if (left === null) return null
  const low = left <= 60
  return (
    <div aria-live="polite" style={{
      position: 'fixed', top: 12, right: 16, zIndex: 40, padding: '6px 12px', borderRadius: 999,
      fontVariantNumeric: 'tabular-nums', fontSize: 13,
      background: low ? 'rgba(255,107,107,0.15)' : 'rgba(255,255,255,0.06)',
      color: low ? '#ff6b6b' : 'inherit',
    }}>
      {left === 0 ? timeUpText : `${label} ${formatClock(left)}`}
    </div>
  )
}

// AI-led: the candidate closes an answer (button or Space when not typing).
export function AnswerDoneButton({ label, hint, onDone, disabled }) {
  useEffect(() => {
    function onKey(e) {
      if (e.code !== 'Space' || e.repeat || disabled) return
      const tag = (e.target?.tagName || '').toLowerCase()
      if (tag === 'input' || tag === 'textarea' || e.target?.isContentEditable) return
      e.preventDefault()
      onDone()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onDone, disabled])
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
      <button className="btn btn--primary" onClick={onDone} disabled={disabled}>{label}</button>
      <span style={{ fontSize: 12, color: 'var(--color-muted)' }}>{hint}</span>
    </div>
  )
}
