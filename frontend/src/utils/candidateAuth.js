// Candidate link token (?t= in the meeting link). The backend signs it for ONE
// interview; the candidate room sends it on every candidate-facing call as
// X-Candidate-Token. Kept in sessionStorage too, so a reload of a URL whose
// query got lost (or an in-app navigation) still carries it.

const KEY = (interviewId) => `vh-ct:${interviewId}`

export function candidateToken(interviewId) {
  let fromUrl = null
  try {
    fromUrl = new URLSearchParams(window.location.search).get('t')
  } catch {
    // no window (tests) — fall through to storage
  }
  try {
    if (fromUrl) {
      sessionStorage.setItem(KEY(interviewId), fromUrl)
      return fromUrl
    }
    return sessionStorage.getItem(KEY(interviewId))
  } catch {
    return fromUrl
  }
}

// One candidate session at a time: this page's lease id (random per page
// load, never shared with another tab). Sent on every candidate call so the
// backend refuses writes from a page that lost the lease to another tab.
let pageSession = null

export function setCandidateSession(interviewId, sessionId) {
  pageSession = sessionId ? { interviewId, sessionId } : null
}

export function candidateSessionId(interviewId) {
  return pageSession && pageSession.interviewId === interviewId ? pageSession.sessionId : null
}

export function candidateHeaders(interviewId) {
  const token = candidateToken(interviewId)
  const headers = token ? { 'X-Candidate-Token': token } : {}
  const sessionId = candidateSessionId(interviewId)
  if (sessionId) headers['X-Candidate-Session'] = sessionId
  return headers
}
