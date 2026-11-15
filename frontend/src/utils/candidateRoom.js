// Which room the candidate link /interview/:id opens (SOW-13 §3), from the
// candidate view of that session: the OA test page, the human-led call, or
// the AI-led room (today's InterviewRoom, also the fallback for old views).
export function roomFor(view) {
  if (view?.session_type === 'oa') return 'oa'
  if (view?.session_mode === 'human_led') return 'call'
  return 'ai'
}
