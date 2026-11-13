import { formatMmSs, kindLabel } from '@/utils/proctorCheckpoints.js'

// HR-only list of silent-proctoring checkpoints (observer room + review page).
// One row per checkpoint: time from the proctoring start (mm:ss), kind, note.
// `checkpoints` must already be sorted by start_s (the merge util and the
// backend both do).
export default function ProctorCheckpointList({ checkpoints, emptyText = 'Chưa có mốc nào.', maxHeight = 240 }) {
  if (!checkpoints || checkpoints.length === 0) {
    return <p style={{ margin: 0, fontSize: 12.5, color: 'var(--color-muted)' }}>{emptyText}</p>
  }
  return (
    <ul style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight, overflowY: 'auto' }}>
      {checkpoints.map((cp) => (
        <li
          key={cp.checkpoint_id}
          style={{
            display: 'flex', gap: 10, alignItems: 'baseline', padding: '6px 0',
            borderBottom: '1px solid rgba(255,255,255,0.04)', fontSize: 12.5,
          }}
        >
          <span style={{ fontVariantNumeric: 'tabular-nums', color: 'var(--color-accent)', fontWeight: 600 }}>
            {formatMmSs(cp.start_s)}
          </span>
          <span style={{ fontWeight: 600, whiteSpace: 'nowrap' }}>{kindLabel(cp.kind)}</span>
          <span style={{ color: 'var(--color-muted)', minWidth: 0 }}>{cp.note}</span>
        </li>
      ))}
    </ul>
  )
}
