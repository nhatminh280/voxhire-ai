// Interviewer link token (?t= in /join/:id, SOW-13 P2). The backend signs it
// for ONE session; interviewer pages send it as X-Interviewer-Token (see
// api/interviewer.js interviewerHeaders, which falls back to the HR login).
// Kept in sessionStorage too, so a reload that lost the query still has it.

const KEY = (sessionId) => `vh-it:${sessionId}`

export function interviewerToken(sessionId, search = globalThis.location?.search) {
  let fromUrl = null
  try {
    fromUrl = new URLSearchParams(search || '').get('t')
  } catch {
    // no URL — fall through to storage
  }
  try {
    if (fromUrl) {
      globalThis.sessionStorage?.setItem(KEY(sessionId), fromUrl)
      return fromUrl
    }
    return globalThis.sessionStorage?.getItem(KEY(sessionId)) ?? null
  } catch {
    return fromUrl
  }
}

// Headers for a link token, or null when there is none (an HR user joins
// with the login instead).
export function linkHeaders(token) {
  return token ? { 'X-Interviewer-Token': token } : null
}
