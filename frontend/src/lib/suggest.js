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

// Merge a reply into the structure as it is NOW (the reply can take ~40 s; HR may have edited meanwhile).
// Returns the new structure and the index of the first added question, or null when nothing was added.
export function applySuggestion(latestStructure, suggested, idFactory) {
  const sc = latestStructure?.screening || { questions: [], followups_max: 3 }
  const old = sc.questions || []
  if (!suggested?.length) return { structure: latestStructure, openIndex: null }
  return {
    structure: { ...latestStructure, screening: { ...sc, questions: appendSuggested(old, suggested, idFactory) } },
    openIndex: old.length,
  }
}

// A new tag drops the hidden `competency` (the AI sets one the editor never shows), so the grader falls back to the
// column of the tag HR can see. The same tag returns the very same question.
export function changeTag(question, tag) {
  if (question.tag === tag) return question
  const { competency, ...rest } = question // eslint-disable-line no-unused-vars
  return { ...rest, tag }
}
