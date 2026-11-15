// The OA test page's pure logic (SOW-13 §5.2): the countdown on the server
// clock, which screen to show, the question navigator, and the autosave
// queue. No React and no "@/" imports, so node:test covers it.

export const AUTOSAVE_DEBOUNCE_MS = 1200 // save this long after the last edit…
export const AUTOSAVE_MAX_WAIT_MS = 8000 // …but never later than this after the first
export const LOW_TIME_S = 300
export const CRITICAL_TIME_S = 60
export const MIN_DESKTOP_WIDTH = 1024

const CLOSED_STATUSES = new Set(['canceled', 'failed'])
const OVER_STATUSES = new Set(['evaluating', 'completed'])

function finite(v) {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

// Server-minus-client clock (s), from a response's server_now.
export function clockOffset(serverNow, clientNowMs = Date.now()) {
  const s = finite(serverNow)
  return s === null ? 0 : s - clientNowMs / 1000
}

// Whole seconds left before the deadline by the server clock; null = no deadline.
export function secondsLeft(deadline, offset = 0, clientNowMs = Date.now()) {
  const d = finite(deadline)
  if (d === null) return null
  return Math.max(0, Math.ceil(d - (clientNowMs / 1000 + (offset || 0))))
}

export function formatCountdown(seconds) {
  if (seconds === null || seconds === undefined) return '--:--'
  const s = Math.max(0, Math.floor(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const pad = (n) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s % 60)}` : `${pad(m)}:${pad(s % 60)}`
}

export function timeTone(seconds) {
  if (seconds === null || seconds === undefined) return 'normal'
  if (seconds <= CRITICAL_TIME_S) return 'critical'
  return seconds <= LOW_TIME_S ? 'low' : 'normal'
}

// Which screen a GET /oa view opens: lobby | resume | submitted | closed.
// A running test after a reload resumes (camera + lease again first).
export function screenFor(view) {
  if (!view) return 'closed'
  if (view.state === 'submitted') return 'submitted'
  if (CLOSED_STATUSES.has(view.status)) return 'closed'
  if (view.state === 'running') return 'resume'
  return OVER_STATUSES.has(view.status) ? 'closed' : 'lobby'
}

export function optionLetter(index) {
  return 'ABCDEF'[index] ?? String(index + 1)
}

// The left navigator: Q1..Qn then T1..Tk, each marked done or not.
// A quiz item is done once answered; a task once its code differs from the starter.
export function navigatorEntries(items, answers = {}, code = {}) {
  const quiz = (items?.quiz ?? []).map((q, i) => ({
    key: `quiz:${q.id}`, kind: 'quiz', id: q.id, index: i, label: `Q${i + 1}`,
    title: q.question, done: answers[q.id] !== undefined && answers[q.id] !== null,
  }))
  const tasks = (items?.tasks ?? []).map((t, i) => ({
    key: `task:${t.id}`, kind: 'task', id: t.id, index: i, label: `T${i + 1}`,
    title: t.title, done: isCodeTouched(code[t.id], t.starter_code),
  }))
  return [...quiz, ...tasks]
}

export function isCodeTouched(code, starter) {
  if (typeof code !== 'string') return false
  return code.trim() !== '' && code.trim() !== String(starter ?? '').trim()
}

export function progressOf(entries) {
  const count = (kind) => {
    const of = entries.filter((e) => e.kind === kind)
    return { done: of.filter((e) => e.done).length, total: of.length }
  }
  return { quiz: count('quiz'), tasks: count('task') }
}

// The entry `step` places away from `key` (Previous / Next); null at an end.
export function neighbour(entries, key, step) {
  const at = entries.findIndex((e) => e.key === key)
  if (at < 0) return entries[0]?.key ?? null
  return entries[at + step]?.key ?? null
}

// The confirm dialog's warning about unfinished work, or null when all is done.
export function submitWarning(progress) {
  const parts = []
  const openQuiz = progress.quiz.total - progress.quiz.done
  const openTasks = progress.tasks.total - progress.tasks.done
  if (openQuiz > 0) parts.push(`${openQuiz} unanswered question${openQuiz === 1 ? '' : 's'}`)
  if (openTasks > 0) parts.push(`${openTasks} coding task${openTasks === 1 ? '' : 's'} without code`)
  return parts.length ? `You still have ${parts.join(' and ')}.` : null
}

export function isDesktopViewport(width, coarsePointer = false) {
  return !coarsePointer && finite(width) !== null && width >= MIN_DESKTOP_WIDTH
}

// ── Autosave queue ───────────────────────────────────────────────────────────
// Edits wait in a queue and are sent once the candidate pauses (debounce) or
// at the latest MAX_WAIT after the first unsaved edit. A failed batch goes
// back into the queue under any newer edit.

export function emptyQueue() {
  return { answers: {}, code: {}, firstAt: null, lastAt: null }
}

function touched(queue, nowMs) {
  return { firstAt: queue.firstAt ?? nowMs, lastAt: nowMs }
}

export function queueAnswer(queue, itemId, choice, nowMs = Date.now()) {
  return { ...queue, answers: { ...queue.answers, [itemId]: choice }, ...touched(queue, nowMs) }
}

export function queueCode(queue, taskId, code, nowMs = Date.now()) {
  return { ...queue, code: { ...queue.code, [taskId]: code }, ...touched(queue, nowMs) }
}

export function hasPending(queue) {
  return Object.keys(queue.answers).length > 0 || Object.keys(queue.code).length > 0
}

export function flushDue(queue, nowMs = Date.now(), {
  debounceMs = AUTOSAVE_DEBOUNCE_MS, maxWaitMs = AUTOSAVE_MAX_WAIT_MS,
} = {}) {
  if (!hasPending(queue)) return false
  return nowMs - queue.lastAt >= debounceMs || nowMs - queue.firstAt >= maxWaitMs
}

export function takeBatch(queue) {
  return { batch: { answers: queue.answers, code: queue.code }, queue: emptyQueue() }
}

export function requeue(queue, batch, nowMs = Date.now()) {
  const answers = { ...batch.answers, ...queue.answers }
  const code = { ...batch.code, ...queue.code }
  if (!Object.keys(answers).length && !Object.keys(code).length) return queue
  return { answers, code, firstAt: queue.firstAt ?? nowMs, lastAt: queue.lastAt ?? nowMs }
}

// A view's answers / code with the queued (unsaved) edits on top.
export function withPending(saved, pending) {
  return { ...(saved || {}), ...(pending || {}) }
}
