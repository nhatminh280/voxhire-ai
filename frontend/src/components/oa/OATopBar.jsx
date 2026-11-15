import { useEffect, useRef } from 'react'
import { Icon, Spinner } from '@/components/icons.jsx'
import { formatCountdown, timeTone } from '@/utils/oaTest.js'

const TONE_STYLE = {
  normal: { color: 'var(--color-text)', background: 'rgba(255,255,255,0.06)', border: 'var(--color-border)' },
  low: { color: '#fbbf24', background: 'rgba(251,191,36,0.12)', border: 'rgba(251,191,36,0.4)' },
  critical: { color: '#ff6b6b', background: 'rgba(255,107,107,0.14)', border: 'rgba(255,107,107,0.45)' },
}

const SAVE_TEXT = {
  idle: '',
  pending: 'Unsaved changes',
  saving: 'Saving…',
  saved: 'All changes saved',
  error: 'Not saved yet — retrying',
}

// The candidate's own camera, small: a reminder that the test is recorded.
function SelfView({ stream }) {
  const ref = useRef(null)
  useEffect(() => {
    if (ref.current) ref.current.srcObject = stream ?? null
  }, [stream])
  if (!stream) return null
  return (
    <div title="Your camera is being recorded" style={{ position: 'relative', width: 72, height: 42,
      borderRadius: 8, overflow: 'hidden', background: '#000', border: '1px solid var(--color-border)' }}>
      <video ref={ref} autoPlay playsInline muted style={{ width: '100%', height: '100%', objectFit: 'cover',
        transform: 'scaleX(-1)' }} />
      <span aria-hidden="true" style={{ position: 'absolute', top: 4, left: 4, width: 7, height: 7,
        borderRadius: '50%', background: '#ff4d4f' }} />
    </div>
  )
}

// The running test's top bar: who and what, the time left on the server
// clock, the autosave state, the camera, and "Submit test".
export default function OATopBar({ name, position, left, saveState = 'idle', stream, onSubmit, submitting }) {
  const tone = TONE_STYLE[timeTone(left)]
  return (
    <header style={{ height: 64, flexShrink: 0, display: 'flex', alignItems: 'center', gap: 16, padding: '0 20px',
      borderBottom: '1px solid var(--color-border)', background: 'var(--color-surface)' }}>
      <div style={{ minWidth: 0, flex: 1 }}>
        <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--color-text)', whiteSpace: 'nowrap',
          overflow: 'hidden', textOverflow: 'ellipsis' }}>
          {name || 'Candidate'}
        </div>
        <div style={{ fontSize: 12, color: 'var(--color-muted)', whiteSpace: 'nowrap', overflow: 'hidden',
          textOverflow: 'ellipsis' }}>
          Online assessment{position ? ` · ${position}` : ''}
        </div>
      </div>

      <div role="timer" aria-live="off" aria-label={`Time left ${formatCountdown(left)}`}
        style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 14px', borderRadius: 999,
          fontVariantNumeric: 'tabular-nums', fontSize: 18, fontWeight: 700, color: tone.color,
          background: tone.background, border: `1px solid ${tone.border}` }}>
        <Icon name="clock" size={18} />
        {formatCountdown(left)}
      </div>

      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 14 }}>
        <span aria-live="polite" style={{ fontSize: 12, whiteSpace: 'nowrap',
          color: saveState === 'error' ? '#fbbf24' : 'var(--color-muted)' }}>
          {SAVE_TEXT[saveState] ?? ''}
        </span>
        <SelfView stream={stream} />
        <button type="button" className="btn btn--primary btn--sm" onClick={onSubmit} disabled={submitting}>
          {submitting ? <Spinner size={14} /> : <Icon name="spark" size={14} />}
          Submit test
        </button>
      </div>
    </header>
  )
}
