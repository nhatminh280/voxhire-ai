// LINK_OTP: a mailed link opens nothing until the code sent to its mailbox is typed. The backend then hands this browser
// its own token (candidate) or device secret (interviewer), kept in localStorage so a new tab does not ask again.
const store = (kind, sid) => ({
  get: () => { try { return localStorage.getItem(`vx_dev_${kind}_${sid}`) } catch { return null } },
  set: (v) => { try { v ? localStorage.setItem(`vx_dev_${kind}_${sid}`, v) : localStorage.removeItem(`vx_dev_${kind}_${sid}`) } catch { /* private mode */ } },
})
export const candidateDevice = (sid) => store('cand', sid)
export const interviewerDevice = (sid) => store('iv', sid)

export function claims(token) {
  try { return JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))) } catch { return null }
}

// The token to use for a link: this browser's own one while it belongs to the same link and has not ended.
export function pickToken(link, device, nowS = Date.now() / 1000) {
  const d = device && claims(device)
  if (!d || d.exp <= nowS) return link
  const l = link && claims(link)
  return !l || (l.sub === d.sub && l.v === d.v) ? device : link
}

// A 409 that means "this phase is over", not "this device was replaced" (the page is told that by onRefused).
export const isOver = (e) => e?.status === 409 && e.detail !== 'device_replaced'

// The backend refused `token`: another device typed a newer code (device_replaced), or it now wants one (verify_required).
// Any call of the page can meet it, so it is announced; a late call with a token no longer in use is ignored.
const REFUSED = 'vx-entry-refused'
export const announceRefused = (detail, token) => {
  if (token && ['device_replaced', 'verify_required'].includes(detail) && typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(REFUSED, { detail: { detail, token } }))
}
export const onRefused = (token, fn) => {
  const h = (e) => { if (e.detail.token === token) fn(e.detail.detail) }
  window.addEventListener(REFUSED, h)
  return () => window.removeEventListener(REFUSED, h)
}
