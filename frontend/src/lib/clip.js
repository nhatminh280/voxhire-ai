// "Internal paste" (#34, the user's call on 29/11): a large paste in the editor that repeats the last copy / cut made in
// the editor itself is the candidate moving their own code, not code from outside. Only a hash of the text is kept in
// memory, never the text, and nothing of it is sent: the event carries `internal: true` only. Pure, unit-tested.

// The same text however the OS wrote its line ends, with the outer blank space ignored.
const normalize = (text) => String(text ?? '').replace(/\r\n?/g, '\n').trim()

// cyrb53: a fast 53-bit string hash (not cryptographic: it only has to tell two copies apart).
export function clipHash(text) {
  const s = normalize(text)
  let h1 = 0xdeadbeef
  let h2 = 0x41c6ce57
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i)
    h1 = Math.imul(h1 ^ c, 2654435761)
    h2 = Math.imul(h2 ^ c, 1597334677)
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909)
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909)
  return 4294967296 * (2097151 & h2) + (h1 >>> 0)
}

// The last copy / cut of the editor: remember(text) after one, forget() after a copy outside it (the clipboard then
// holds something else), isInternal(text) at a paste.
export function clipMemory() {
  let last = null
  return {
    remember(text) { last = normalize(text) ? clipHash(text) : null },
    forget() { last = null },
    isInternal(text) { return last != null && normalize(text) !== '' && clipHash(text) === last },
  }
}

// The text a copy / cut event takes from the editor, after the editor's own handler ran (bubble phase): what it put on
// the clipboard, else the selection of the text field it fired on (Monaco keeps the selection in a hidden textarea),
// else the page selection.
export function copiedText(e) {
  const data = e?.clipboardData?.getData?.('text/plain') || e?.clipboardData?.getData?.('text')
  if (data) return data
  const t = e?.target
  if (t && typeof t.value === 'string' && typeof t.selectionStart === 'number' && t.selectionEnd > t.selectionStart) {
    return t.value.slice(t.selectionStart, t.selectionEnd)
  }
  return (typeof window !== 'undefined' && window.getSelection?.()?.toString()) || ''
}
