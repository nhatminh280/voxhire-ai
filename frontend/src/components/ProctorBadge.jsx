import { Icon } from '@/components/icons.jsx'

// The proctoring violation counter (ui:proctor_count). Shown to the candidate
// and to the HR observer; it never ends the session (SOW-04 D7). Each new
// count re-mounts the chip (key = count), which replays the flash animation.
//
// `labels`: { warnings, warningsHint } — the session language for the
// candidate, English for HR. `detail`: optional extra text (HR: last kind).
export default function ProctorBadge({ state, labels, detail }) {
  const { count = 0 } = state || {}
  const hot = count > 0
  const text = `${labels.warnings} ${count}`
  return (
    <span
      key={count}
      className={`pc ${hot ? 'pc--hot' : ''}`}
      title={labels.warningsHint}
      role="status"
      aria-live="polite"
    >
      <Icon name="shield" size={12} />
      {text}
      {detail && <span className="pc__detail">· {detail}</span>}
    </span>
  )
}
