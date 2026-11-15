// Media devices the page can see (SOW-13 P8): cameras, microphones and
// speakers from navigator.mediaDevices.enumerateDevices(). A web page cannot
// list other USB devices without a user prompt — that is reported once as
// "not checkable" instead. Pure (no DOM): useProctoring feeds it the lists.

const KIND_NAME = { videoinput: 'camera', audioinput: 'microphone', audiooutput: 'speaker' }
const KIND_ORDER = ['camera', 'microphone', 'speaker']
// Chrome lists the default / communications device twice under these ids.
const ALIASES = new Set(['default', 'communications'])

// enumerateDevices() → [{ key, kind, label }] (kind = camera | microphone |
// speaker). Before the page has camera / mic permission the ids are empty:
// such a device gets a positional key, so only counts are compared.
export function normalizeDevices(list) {
  const out = []
  const seen = {}
  for (const d of list || []) {
    const kind = KIND_NAME[d?.kind]
    if (!kind || ALIASES.has(d.deviceId)) continue
    seen[kind] = (seen[kind] || 0) + 1
    const id = d.deviceId || ''
    out.push({
      key: id ? `${kind}:${id}` : `${kind}:#${seen[kind]}`,
      kind,
      label: (d.label || '').trim(),
      anonymous: !id,
    })
  }
  return out
}

// What changed between two normalized lists: { added: [...], removed: [...] }.
// When either list is anonymous (no permission), devices are matched by kind
// and count only, so a permission grant alone is not a change.
export function diffDevices(before, after) {
  const anonymous = [...before, ...after].some((d) => d.anonymous)
  if (anonymous) {
    const added = []
    const removed = []
    for (const kind of KIND_ORDER) {
      const was = before.filter((d) => d.kind === kind)
      const now = after.filter((d) => d.kind === kind)
      if (now.length > was.length) added.push(...now.slice(was.length))
      if (was.length > now.length) removed.push(...was.slice(now.length))
    }
    return { added, removed }
  }
  const beforeKeys = new Set(before.map((d) => d.key))
  const afterKeys = new Set(after.map((d) => d.key))
  return {
    added: after.filter((d) => !beforeKeys.has(d.key)),
    removed: before.filter((d) => !afterKeys.has(d.key)),
  }
}

export function hasChanges(diff) {
  return Boolean(diff && (diff.added.length || diff.removed.length))
}

function one(device) {
  return device.label ? `${device.kind} (${device.label})` : device.kind
}

// "1 camera (FaceTime HD), 2 microphones (Built-in, AirPods), 1 speaker"
export function describeDevices(devices) {
  const parts = []
  for (const kind of KIND_ORDER) {
    const list = devices.filter((d) => d.kind === kind)
    if (!list.length) continue
    const labels = list.map((d) => d.label).filter(Boolean)
    const name = `${list.length} ${kind}${list.length > 1 ? 's' : ''}`
    parts.push(labels.length ? `${name} (${labels.join(', ')})` : name)
  }
  return parts.length ? parts.join(', ') : 'no camera, microphone or speaker'
}

// "added: microphone (AirPods), speaker (AirPods); removed: camera"
export function describeDiff(diff) {
  const parts = []
  if (diff.added.length) parts.push(`added: ${diff.added.map(one).join(', ')}`)
  if (diff.removed.length) parts.push(`removed: ${diff.removed.map(one).join(', ')}`)
  return parts.join('; ')
}
