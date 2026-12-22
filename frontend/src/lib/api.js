// Fetch wrapper. Three callers, three token stores (SOW-02 §2.6):
//   hr          → localStorage 'vx_hr'      (the one HR login)
//   candidate   → the ?t= of the phase link (kept in sessionStorage per session)
//   interviewer → JWT returned by /room/:sid/join (sessionStorage per session)
import { announceRefused } from './entryCode.js'
import { humanize } from './i18n.js'

export class ApiError extends Error {
  constructor(status, detail) { super(typeof detail === 'string' ? detail : JSON.stringify(detail)); this.status = status; this.detail = detail }
}

export const hrToken = {
  get: () => { try { return localStorage.getItem('vx_hr') } catch { return null } },
  set: (t) => { try { t ? localStorage.setItem('vx_hr', t) : localStorage.removeItem('vx_hr') } catch { /* private mode */ } },
}

export const scopedToken = (kind, sid) => ({
  get: () => { try { return sessionStorage.getItem(`vx_${kind}_${sid}`) } catch { return null } },
  set: (t) => { try { sessionStorage.setItem(`vx_${kind}_${sid}`, t) } catch { /* ignore */ } },
})

export async function request(method, path, { body, token, raw } = {}) {
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  let payload
  if (body instanceof FormData || body instanceof Blob) payload = body
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body) }
  const r = await fetch(path, { method, headers, body: payload })
  if (raw) return r
  const text = await r.text()
  let data = null
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!r.ok) {
    if (r.status === 401 && token && token === hrToken.get()) { hrToken.set(null); if (!location.pathname.startsWith('/login')) location.assign('/login') }
    announceRefused(data?.detail, token)
    throw new ApiError(r.status, data?.detail ?? data)
  }
  return data
}

// HR client
export const hr = {
  get: (p) => request('GET', `/api${p}`, { token: hrToken.get() }),
  post: (p, body) => request('POST', `/api${p}`, { body, token: hrToken.get() }),
  put: (p, body) => request('PUT', `/api${p}`, { body, token: hrToken.get() }),
  patch: (p, body) => request('PATCH', `/api${p}`, { body, token: hrToken.get() }),
  del: (p) => request('DELETE', `/api${p}`, { token: hrToken.get() }),
}

// A client bound to one token (candidate or interviewer)
export const client = (token) => ({
  get: (p) => request('GET', `/api${p}`, { token }),
  post: (p, body) => request('POST', `/api${p}`, { body, token }),
  put: (p, body) => request('PUT', `/api${p}`, { body, token }),
  del: (p) => request('DELETE', `/api${p}`, { token }),
  raw: (method, p, body) => request(method, `/api${p}`, { body, token, raw: true }),
})

// Backend errors are codes (detail string); t maps errors.<code> and falls back to the humanized code. No t → humanized code.
export const errText = (e, t) => {
  const d = e?.detail
  if (Array.isArray(d)) return d.map((x) => `${x.loc?.slice(-1)[0]}: ${x.msg}`).join('; ')
  if (typeof d === 'string' && t) return t(`errors.${d}`)
  return humanize(d ?? e?.message ?? e)
}
