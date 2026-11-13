// Silent-proctoring checkpoints for the HR pages (F14). Pure and React-free,
// like roomMessages.js, so the merge rules are unit-testable.
//
// A checkpoint is one episode of cheating signals (`ProctorCheckpoint` in the
// worker contract). The live room messages only cover the CURRENT worker job:
// when the candidate reloads, a new job starts and its list starts again from
// its own checkpoints. So the HR page never replaces its list — it merges by
// `checkpoint_id`, and the number it shows is the number of distinct ids it
// holds. The backend (B14) keeps every checkpoint; the page seeds from it.

const KIND_LABELS = {
  tab_switch: 'Chuyển tab',
  gaze_away: 'Nhìn ra ngoài màn hình',
  secondary_monitor: 'Màn hình thứ hai',
  multiple_faces: 'Có thêm khuôn mặt',
  phone_detected: 'Có điện thoại trước camera',
}

// Unknown kinds are still shown (the worker accepts new ones): raw id.
export function kindLabel(kind) {
  return KIND_LABELS[kind] || String(kind || '—')
}

function _num(value, fallback = 0) {
  const n = Number(value)
  return Number.isFinite(n) ? n : fallback
}

// Keep only well-formed checkpoints: an object with a non-empty string id.
function _clean(cp) {
  if (!cp || typeof cp !== 'object') return null
  if (typeof cp.checkpoint_id !== 'string' || !cp.checkpoint_id) return null
  return {
    checkpoint_id: cp.checkpoint_id,
    kind: typeof cp.kind === 'string' ? cp.kind : '',
    start_ts: _num(cp.start_ts),
    end_ts: _num(cp.end_ts),
    start_s: _num(cp.start_s),
    end_s: _num(cp.end_s),
    n_signals: Math.max(1, Math.trunc(_num(cp.n_signals, 1))),
    note: typeof cp.note === 'string' ? cp.note : '',
  }
}

// Same rule as the backend upsert: a re-sent id overwrites, but end_ts / end_s /
// n_signals only grow (a late older copy never shrinks an episode) and the note
// follows the copy with the larger signal count.
function _combine(old, incoming) {
  const keepOldNote = old.n_signals > incoming.n_signals
  return {
    ...incoming,
    end_ts: Math.max(old.end_ts, incoming.end_ts),
    end_s: Math.max(old.end_s, incoming.end_s),
    n_signals: Math.max(old.n_signals, incoming.n_signals),
    note: keepOldNote ? old.note : incoming.note,
  }
}

// Merge `incoming` checkpoints into `list` by checkpoint_id: add new ids,
// combine known ones, NEVER drop an id already held. Sorted by start_s.
// Returns the same array when nothing changed (no needless re-render).
export function mergeCheckpoints(list, incoming) {
  const current = Array.isArray(list) ? list : []
  const byId = new Map(current.map((cp) => [cp.checkpoint_id, cp]))
  let changed = false
  for (const raw of Array.isArray(incoming) ? incoming : []) {
    const cp = _clean(raw)
    if (!cp) continue
    const old = byId.get(cp.checkpoint_id)
    const next = old ? _combine(old, cp) : cp
    if (!old || JSON.stringify(old) !== JSON.stringify(next)) {
      byId.set(cp.checkpoint_id, next)
      changed = true
    }
  }
  if (!changed) return current
  return [...byId.values()].sort(
    (a, b) => a.start_s - b.start_s || a.checkpoint_id.localeCompare(b.checkpoint_id),
  )
}

// ui:proctor_checkpoint (one opened checkpoint) and ui:proctor_checkpoints
// (the current job's whole list) → the next list. Other types: same reference.
export function applyCheckpointMessage(list, msg) {
  if (msg?.type === 'ui:proctor_checkpoint') {
    return mergeCheckpoints(list, [msg.checkpoint])
  }
  if (msg?.type === 'ui:proctor_checkpoints') {
    return mergeCheckpoints(list, msg.checkpoints)
  }
  return list
}

// The seed from the backend (GET .../proctor-checkpoints) merges with whatever
// the live messages already delivered while the request was in flight.
export function seedCheckpoints(list, fetched) {
  return mergeCheckpoints(list, fetched)
}

// How many distinct checkpoints the page holds.
export function checkpointCount(list) {
  return new Set((Array.isArray(list) ? list : []).map((cp) => cp.checkpoint_id)).size
}

// Seconds from the proctoring start → "mm:ss" (minutes may pass 59).
export function formatMmSs(seconds) {
  const total = Math.max(0, Math.floor(_num(seconds)))
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
}
