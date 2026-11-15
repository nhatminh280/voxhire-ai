// A readable reason for something that failed, for texts HR reads (the
// integrity report): an Error's message, or — for a DOM Event such as a
// script or wasm that failed to load — its type, never "[object Event]".
export function errorText(e) {
  if (typeof e === 'string') return e
  if (typeof e?.message === 'string' && e.message) return e.message
  if (typeof e?.type === 'string' && e.type) {
    const src = e.target?.src || e.target?.href
    const file = src ? String(src).split(/[?#]/)[0].split('/').filter(Boolean).pop() : null
    return file ? `${e.type} loading ${file}` : `${e.type} event`
  }
  const text = String(e ?? '')
  return text && !text.startsWith('[object ') ? text : 'unknown error'
}
