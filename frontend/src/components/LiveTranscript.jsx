import { useEffect, useRef } from 'react'
import { Icon } from '@/components/icons.jsx'

// Candidate-facing live transcript (P11): finalized turns (solid, from
// ui:transcript + the join/reconnect backfill) and the current interim STT
// hypothesis (greyed, replaced until its final lands). Auto-scrolls unless
// the candidate scrolled up to read.

function entryLabel(role) {
  // 'hr' (P14 tier 2): the HR observer's spoken remark, transcribed by the
  // worker's sidecar — labelled for both rooms (the candidate hears it too).
  if (role === 'agent') return 'Interviewer'
  if (role === 'hr') return 'HR'
  return 'You'
}

export default function LiveTranscript({ entries, interim, live }) {
  const listRef = useRef(null)
  const pinnedRef = useRef(true)

  // Stick to the bottom while the candidate is already at the bottom; stop
  // following when they scroll up to re-read.
  useEffect(() => {
    const el = listRef.current
    if (!el) return
    const onScroll = () => {
      const distance = el.scrollHeight - el.scrollTop - el.clientHeight
      pinnedRef.current = distance < 40
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [])

  // Key the follow on the newest entry's identity + the interim text, not a
  // count: past TRANSCRIPT_CAP the length is pinned (each append evicts the
  // oldest), and interim updates replace text without changing a boolean —
  // a count-based dep silently stops following exactly there.
  const last = entries[entries.length - 1]
  useEffect(() => {
    const el = listRef.current
    if (el && pinnedRef.current) el.scrollTop = el.scrollHeight
  }, [last, interim])

  return (
    <div className="lt">
      <div className="lt__head">
        <Icon name="doc" size={13} />
        <span>Live transcript</span>
        <span className={`lt__dot ${live ? 'lt__dot--live' : ''}`} />
      </div>
      <div className="lt__list" ref={listRef}>
        {entries.length === 0 && !interim && (
          <div className="lt__empty">
            The conversation will appear here as it happens.
          </div>
        )}
        {entries.map((e) => (
          // Identity key (role|ts|text), never the array index: at the cap
          // every append shifts all indices, and an index key would remount
          // the whole list on each turn past 200.
          <div key={`${e.role}-${e.ts ?? 'x'}-${e.text}`} className={`lt-msg lt-msg--${e.role}`}>
            <span className="lt-msg__role">{entryLabel(e.role)}</span>
            <span className="lt-msg__text">{e.text}</span>
          </div>
        ))}
        {interim && (
          <div className="lt-msg lt-msg--candidate lt-msg--interim">
            <span className="lt-msg__role">You</span>
            <span className="lt-msg__text">{interim}</span>
          </div>
        )}
      </div>
    </div>
  )
}
