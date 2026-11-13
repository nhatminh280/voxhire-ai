import { Icon } from '@/components/icons.jsx'

// The silent-proctoring counter on the HR observer header (F14): how many
// distinct checkpoints the page holds, plus the newest kind. HR only: the
// candidate never sees any of it. Each new checkpoint re-mounts the chip
// (key = count), which replays the flash animation.
export default function ProctorBadge({ count, detail }) {
  const hot = count > 0
  return (
    <span
      key={count}
      className={`pc ${hot ? 'pc--hot' : ''}`}
      title="Số mốc giám sát khác nhau (chỉ HR thấy, ứng viên không biết)"
      role="status"
      aria-live="polite"
    >
      <Icon name="shield" size={12} />
      {`Mốc giám sát ${count}`}
      {detail && <span className="pc__detail">· {detail}</span>}
    </span>
  )
}
