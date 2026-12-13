// HR's closing facts (#70 B2): the AI answers the candidate's questions about the company from these only.
// The form edits them as one fact per line; the server trims them and drops blank lines on save.

export const MAX_FACTS = 20 // the backend's orchestrator.MAX_FACTS (the Orchestrator contract limit)

export const factsToText = (facts) => (Array.isArray(facts) ? facts.join('\n') : '')

// Keep every line while HR types (a trailing blank line is the next fact being written).
export const textToFacts = (text) => String(text ?? '').split('\n')

export const factCount = (facts) => (Array.isArray(facts) ? facts.filter((f) => String(f).trim()).length : 0)
