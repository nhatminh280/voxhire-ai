// Pure helpers for the "AI suggest" button in the Phase 2 question editor.

// Text of every question in the editor (saved or not), trimmed, blanks dropped: the AI must not repeat them.
export const existingTexts = (questions) =>
  (questions || []).map((q) => String(q?.text ?? '').trim()).filter(Boolean)

// Append suggested questions at the end, each with a fresh id that clashes with no existing id,
// even when several arrive in the same millisecond. Every field the server sent is kept.
export function appendSuggested(questions, suggested, idFactory = () => `q${Date.now().toString(36)}`) {
  const list = [...(questions || [])]
  const used = new Set(list.map((q) => q.id))
  for (const s of suggested || []) {
    const base = idFactory()
    let id = base
    for (let n = 2; used.has(id); n++) id = `${base}-${n}`
    used.add(id)
    list.push({ ...s, id })
  }
  return list
}
