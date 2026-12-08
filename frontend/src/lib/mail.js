// A 'sending' outcome mail is still inside the SMTP call for a short while; the resend
// endpoint is not idempotent, so a click then would mail the candidate twice.
const STALE_SENDING_MS = 2 * 60 * 1000

// last = the completed decision row ({mail_status, decided_at: ISO string}).
export function canResend(last, now = Date.now()) {
  const status = last?.mail_status
  if (status?.startsWith('failed')) return true
  if (status !== 'sending') return false
  const at = Date.parse(last.decided_at)
  return Number.isFinite(at) && now - at > STALE_SENDING_MS
}
