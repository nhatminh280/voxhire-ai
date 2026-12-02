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

// One click on "AI suggest", from the request to what the editor should do with the reply. `getNow()` is read AFTER the
// wait (the reply can take ~40 s) so the questions are merged into the editor as it is then, never the one at click
// time. Returns {kind: 'stale' | 'empty' | 'locked' | 'added', structure?, openIndex?}; request errors propagate.
//   stale:  the panel was closed or another phase opened meanwhile (nothing to do)
//   locked: the questions were locked meanwhile (tell HR nothing was added)
//   added:  `structure` is the editor's latest structure plus the new questions (hand it to `onChange`, the one of that same
//           snapshot); open the question at `openIndex`
export async function requestSuggestion({ sid, existing, post, getNow, isAlive, idFactory }) {
  const reply = await post(sid, existing)
  const now = getNow()
  if (!isAlive() || now.sid !== sid) return { kind: 'stale' }
  const suggested = reply?.questions || []
  if (!suggested.length) return { kind: 'empty' } // the backend answers 503 instead, so this is only a guard
  if (now.disabled) return { kind: 'locked' }
  const { structure, openIndex } = applySuggestion(now.structure, suggested, idFactory)
  return { kind: 'added', structure, openIndex, onChange: now.onChange }
}

// The toast for a failed request. Only the errors HR can act on say why (a locked or non-screening session, a case with
// no JD and no CV); anything else is the generic "write them by hand". `errText` turns a detail into words.
export const NEED_JD_OR_CV = 'Add and save a JD or CV in the case first so the AI can suggest questions'
export const SUGGEST_FAILED = 'AI could not suggest questions — please write them by hand.'
export function suggestErrorText(e, errText) {
  if (e?.status === 422 && e?.detail === 'need_jd_or_cv') return NEED_JD_OR_CV
  return e?.status === 409 || e?.status === 422 ? errText(e) : SUGGEST_FAILED
}

// A new tag drops the hidden `competency` (the AI sets one the editor never shows), so the grader falls back to the
// column of the tag HR can see. The same tag returns the very same question.
export function changeTag(question, tag) {
  if (question.tag === tag) return question
  const { competency, ...rest } = question // eslint-disable-line no-unused-vars
  return { ...rest, tag }
}
