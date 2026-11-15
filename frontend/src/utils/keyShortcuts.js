// Shortcuts counted as integrity signals (SOW-13 P7, kind key_shortcut):
// the developer tools keys, PrintScreen, and copy / cut / paste outside an
// editor. Pure (no DOM): useProctoring feeds it the keyboard / clipboard
// events. Alt+Tab never reaches a page — it shows up as a tab switch.

export const SHORTCUT_DEBOUNCE_MS = 2000
// Elements where copy / cut / paste is normal work: anything marked
// data-proctor-allow, and the code editors (Monaco, CodeMirror / Sandpack).
export const ALLOW_SELECTOR = '[data-proctor-allow], .monaco-editor, .cm-editor'

const DEVTOOLS_LETTERS = new Set(['I', 'J', 'C'])

function letterOf(e) {
  // `code` is the physical key (Option+I on a Mac types "ˆ" as `key`)
  if (typeof e.code === 'string' && /^Key[A-Z]$/.test(e.code)) return e.code.slice(3)
  return typeof e.key === 'string' && e.key.length === 1 ? e.key.toUpperCase() : ''
}

// A keydown / keyup → { id, label } for a reportable shortcut, else null.
export function classifyKey(e) {
  if (!e) return null
  if (e.key === 'F12' || e.code === 'F12') return { id: 'devtools', label: 'developer tools (F12)' }
  if (e.key === 'PrintScreen' || e.code === 'PrintScreen') {
    return { id: 'screenshot', label: 'screenshot key (PrintScreen)' }
  }
  const letter = letterOf(e)
  if (!DEVTOOLS_LETTERS.has(letter)) return null
  if ((e.ctrlKey || e.metaKey) && e.shiftKey) {
    return { id: 'devtools', label: `developer tools (${e.metaKey ? 'Cmd' : 'Ctrl'}+Shift+${letter})` }
  }
  if (e.metaKey && e.altKey) return { id: 'devtools', label: `developer tools (Cmd+Option+${letter})` }
  return null
}

// A copy / cut / paste event → { id, label } unless it happened inside an
// allowed element (`allowed`: the target is in ALLOW_SELECTOR).
export function classifyClipboard(type, allowed) {
  if (allowed || !['copy', 'cut', 'paste'].includes(type)) return null
  return { id: type, label: `${type} outside the editor` }
}

// One report per shortcut per `debounceMs`: a held key or a key's down + up
// pair is one report. → (id, now) => true when it should be reported.
export function createDebouncer(debounceMs = SHORTCUT_DEBOUNCE_MS) {
  const last = new Map()
  return (id, now) => {
    const prev = last.get(id)
    if (prev !== undefined && now - prev < debounceMs) return false
    last.set(id, now)
    return true
  }
}
