// Candidate de-duplication (SOW-13 B1, P11): the same email / phone rules as
// the backend (services/people_service.py), so the create form only asks
// for what the server can match, plus the summary the warning modal shows.
// Pure — no imports — so node:test can load it.

export const PHONE_MIN_DIGITS = 9
export const PHONE_MAX_DIGITS = 15
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

// Lower-cased and trimmed; null when empty.
export function normalizeEmail(raw) {
  const value = String(raw ?? '').trim().toLowerCase()
  return value || null
}

// Digits only; a Vietnamese number written internationally (+84… / 84…,
// 11+ digits) becomes its national form 0…; null without digits.
export function normalizePhone(raw) {
  let digits = String(raw ?? '').replace(/[^0-9]/g, '')
  if (!digits) return null
  if (digits.startsWith('84') && digits.length >= 11) {
    const national = digits.slice(2)
    digits = national.startsWith('0') ? national : `0${national}`
  }
  return digits
}

// Enough of an address to look it up (a half-typed one is not).
export function isLookupEmail(raw) {
  const email = normalizeEmail(raw)
  return Boolean(email && EMAIL_SHAPE.test(email))
}

// A whole number: 9-15 digits once normalised.
export function isLookupPhone(raw) {
  const phone = normalizePhone(raw)
  return Boolean(phone && phone.length >= PHONE_MIN_DIGITS && phone.length <= PHONE_MAX_DIGITS)
}

// The phone field is optional; when filled it must be a whole number.
export function isValidPhoneInput(raw) {
  return !String(raw ?? '').trim() || isLookupPhone(raw)
}

// The query for an email / phone pair — only the parts worth a lookup — or
// null when neither is ({email, phone}, each normalised or null).
export function lookupQuery(email, phone) {
  const query = {
    email: isLookupEmail(email) ? normalizeEmail(email) : null,
    phone: isLookupPhone(phone) ? normalizePhone(phone) : null,
  }
  return query.email || query.phone ? query : null
}

// One string per distinct pair (the modal shows once per key); null when
// there is nothing to look up.
export function lookupKey(email, phone) {
  const query = lookupQuery(email, phone)
  return query ? JSON.stringify([query.email, query.phone]) : null
}

export function queryOfKey(key) {
  const [email, phone] = JSON.parse(key)
  return { email, phone }
}

export const INTEGRITY_LABELS = {
  tab_switch: 'Switched away from the test',
  gaze_away: 'Looked away from the screen',
  multiple_faces: 'Another person in view',
  phone_detected: 'Phone in view',
  secondary_monitor: 'Second screen connected',
  device_change: 'Device plugged in or out',
  key_shortcut: 'Keyboard shortcut used',
}

export function kindLabel(kind) {
  return INTEGRITY_LABELS[kind] ?? String(kind).replace(/_/g, ' ')
}

export const DECISION_LABELS = { hire: 'Hired', reject: 'Rejected', hold: 'On hold' }

export function decisionLabel(decision) {
  return decision ? DECISION_LABELS[decision] ?? decision : null
}

// What the warning modal says about a lookup answer {flagged, matches}:
// counts of the matches (mine / another HR user's) and the integrity events
// summed per kind over every match, most frequent first.
export function summarizeMatches(result) {
  const matches = result?.matches ?? []
  const totals = {}
  for (const match of matches) {
    for (const [kind, n] of Object.entries(match.integrity?.kinds ?? {})) {
      totals[kind] = (totals[kind] ?? 0) + n
    }
  }
  const kinds = Object.entries(totals)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([kind, count]) => ({ kind, label: kindLabel(kind), count }))
  return {
    total: matches.length,
    mine: matches.filter((m) => m.mine).length,
    others: matches.filter((m) => !m.mine).length,
    flagged: Boolean(result?.flagged),
    events: kinds.reduce((sum, k) => sum + k.count, 0),
    kinds,
  }
}

export function hasMatches(result) {
  return (result?.matches?.length ?? 0) > 0
}
