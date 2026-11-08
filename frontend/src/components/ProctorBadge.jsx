import { Icon } from '@/components/icons.jsx'

// The proctoring warning counter (ui:proctor_count). Shown on purpose to the
// candidate as a deterrent, and to the HR observer: the same number the
// worker uses to end the session. Each new warning re-mounts the chip (key
// = count), which replays the flash animation.
//
// `labels`: { warnings, warningsHint(max) } — the session language for the
// candidate, English for HR. `detail`: optional extra text (HR: last kind).
export default function ProctorBadge({ state, labels, detail }) {
  const { count = 0, max = null, ending = false } = state || {}
  const hot = count > 0
  const text = max ? `${labels.warnings} ${count}/${max}` : `${labels.warnings} ${count}`
  return (
    <span
      key={count}
      className={`pc ${hot ? 'pc--hot' : ''} ${ending ? 'pc--final' : ''}`}
      title={labels.warningsHint(max)}
      role="status"
      aria-live="polite"
    >
      <Icon name="shield" size={12} />
      {text}
      {detail && <span className="pc__detail">· {detail}</span>}
    </span>
  )
}
