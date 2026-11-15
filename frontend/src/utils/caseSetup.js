// Pure helpers of the HR case setup screen and the final report (SOW-13
// hr-ui, §5-§6): phase status and decision labels, the phase a case opens
// on, bank refs, the OA and screening session structures, the schedule
// field, integrity labels and the video seek label. No "@/…" imports, so
// node:test can load it (utils/caseSetup.test.js).

// ── Phases ───────────────────────────────────────────────────────────────────

// The three phases of a case (SOW-13 P1), in order.
export const PHASES = [
  { phase: 1, type: 'oa', title: 'OA' },
  { phase: 2, type: 'screening', title: 'Screening' },
  { phase: 3, type: 'technical', title: 'Interview' },
]

export function phaseTitle(n) {
  return PHASES.find((p) => p.phase === n)?.title ?? `Phase ${n}`
}

// Which setup panel a phase shows: by its session type, else by its number.
export function panelKind(phase) {
  const type = phase?.session?.type ?? PHASES.find((p) => p.phase === phase?.phase)?.type
  if (type === 'oa') return 'oa'
  if (type === 'screening') return 'screening'
  return 'interview'
}

export function modeLabel(mode) {
  if (mode === 'ai_led') return 'AI interviewer'
  if (mode === 'human_led') return 'Human interviewer'
  return null
}

function humanize(text) {
  const s = String(text ?? '').replaceAll('_', ' ').trim()
  return s ? s[0].toUpperCase() + s.slice(1) : 'Other'
}

// Session status → what the stepper says. `tone` picks the badge style;
// `at` is the start time of a scheduled phase.
const STATUS = {
  draft: { key: 'not_set_up', label: 'Not set up', tone: 'idle' },
  created: { key: 'scheduled', label: 'Scheduled', tone: 'scheduled' },
  scheduled: { key: 'scheduled', label: 'Scheduled', tone: 'scheduled' },
  in_progress: { key: 'in_progress', label: 'In progress', tone: 'in-progress' },
  evaluating: { key: 'evaluating', label: 'Evaluating', tone: 'evaluating' },
  completed: { key: 'completed', label: 'Completed', tone: 'completed' },
  canceled: { key: 'canceled', label: 'Canceled', tone: 'canceled' },
  failed: { key: 'failed', label: 'Failed', tone: 'failed' },
}

export function phaseStatus(session) {
  if (!session) return { ...STATUS.draft, at: null }
  const known = STATUS[session.status]
  const s = known ?? { key: session.status, label: humanize(session.status), tone: 'idle' }
  return { ...s, at: s.key === 'scheduled' ? session.scheduled_at ?? null : null }
}

// HR's decision on one phase (B8) and the final decision on the case (B10).
export const HR_DECISIONS = [
  { id: 'pass', label: 'Pass', done: 'Passed', tone: 'completed' },
  { id: 'fail', label: 'Fail', done: 'Failed', tone: 'failed' },
  { id: 'hold', label: 'Hold', done: 'On hold', tone: 'scheduled' },
]

export const FINAL_DECISIONS = [
  { id: 'hire', label: 'Hire', done: 'Hire', tone: 'completed' },
  { id: 'reject', label: 'Reject', done: 'Reject', tone: 'failed' },
  { id: 'hold', label: 'Hold', done: 'On hold', tone: 'scheduled' },
]

export function hrDecision(id) {
  return HR_DECISIONS.find((d) => d.id === id) ?? null
}

export function finalDecision(id) {
  return FINAL_DECISIONS.find((d) => d.id === id) ?? null
}

const isPassed = (phase) => phase?.session?.status === 'completed' && phase?.hr?.decision === 'pass'

// The phase the setup screen opens on: the first one not yet completed AND
// passed — a completed phase still waiting for HR's evaluation (or failed /
// on hold) stays the current one, since the next phase is gated on it (P1).
// Once every phase is passed: the last one.
export function defaultPhase(phases = []) {
  const ordered = [...(phases ?? [])].sort((a, b) => a.phase - b.phase)
  const open = ordered.find((p) => !isPassed(p))
  return (open ?? ordered[ordered.length - 1])?.phase ?? 1
}

// What HR may do with a session in its current status. Content is editable
// and the invite can be sent only before approval (draft); the backend
// refuses a reschedule / cancel of a draft, evaluating or completed session.
export const isDraft = (session) => session?.status === 'draft'

export function canReschedule(session) {
  return ['created', 'scheduled', 'canceled', 'failed'].includes(session?.status)
}

export function canCancel(session) {
  return ['created', 'scheduled'].includes(session?.status)
}

export function hasResults(session) {
  return ['evaluating', 'completed'].includes(session?.status)
}

// The phases where people join as interviewers: a human-led screening and
// the phase-3 interview (SOW-13 B2, §5.1).
export function needsInterviewers(phase) {
  const kind = panelKind(phase)
  return kind === 'interview' || (kind === 'screening' && phase?.session?.mode === 'human_led')
}

// ── Bank refs ("<id>@<version>", backend bank_service.parse_ref) ─────────────

export function bankRef(item) {
  return `${item.id}@${item.version}`
}

export function parseRef(ref) {
  const [id, version] = String(ref ?? '').split('@')
  return { id, version: version ? Number(version) : null }
}

export const isPicked = (refs, item) => refs.some((r) => parseRef(r).id === String(item.id))

// Check / uncheck a bank item. A newly checked item is referenced at its
// current version; an item that stays checked keeps the version it was
// saved with (the order of the refs is the order the candidate sees).
export function toggleRef(refs, item) {
  return isPicked(refs, item)
    ? refs.filter((r) => parseRef(r).id !== String(item.id))
    : [...refs, bankRef(item)]
}

// ── OA structure (SOW-13 §5.2) ───────────────────────────────────────────────

export const OA_PARTS = [
  { id: 'quiz', kind: 'quiz', bankKind: 'quiz', title: 'Quiz', defaultMinutes: 15 },
  { id: 'coding', kind: 'coding', bankKind: 'dsa', title: 'Coding', defaultMinutes: 45 },
]

// The structure's keys other than its phases (version, integrity notice, …):
// kept when the phases are replaced.
function settingsOf(base) {
  if (!base || typeof base !== 'object') return {}
  const rest = { ...base }
  delete rest.phases
  return rest
}

export function clampMinutes(value, fallback) {
  const n = Math.round(Number(value))
  if (!Number.isFinite(n) || n < 1) return fallback
  return Math.min(n, 240)
}

// {quiz: {minutes, refs}, coding: {minutes, refs}} from a saved structure.
export function parseOaStructure(structure) {
  const phases = structure?.phases ?? []
  const out = {}
  for (const part of OA_PARTS) {
    const mine = phases.filter((p) => p.kind === part.kind)
    const minutes = mine.reduce((sum, p) => sum + (Number(p.minutes) || 0), 0)
    out[part.id] = {
      minutes: minutes || part.defaultMinutes,
      refs: mine.flatMap((p) => p.refs?.problems ?? []),
    }
  }
  return out
}

export function hasOaItems(oa) {
  return OA_PARTS.some((part) => oa?.[part.id]?.refs?.length)
}

// The PUT /sessions/{sid}/structure body: one timed phase per part, an empty
// part left out, on top of the saved structure's other settings.
export function buildOaStructure(oa, base = null) {
  const phases = OA_PARTS
    .filter((part) => oa?.[part.id]?.refs?.length)
    .map((part) => ({
      id: part.id,
      kind: part.kind,
      minutes: clampMinutes(oa[part.id].minutes, part.defaultMinutes),
      refs: { problems: [...oa[part.id].refs] },
    }))
  return { ...settingsOf(base), phases }
}

export function oaTotalMinutes(oa) {
  return OA_PARTS
    .filter((part) => oa?.[part.id]?.refs?.length)
    .reduce((sum, part) => sum + clampMinutes(oa[part.id].minutes, part.defaultMinutes), 0)
}

// Bank rows of one kind. The `kind` query filter is the oa slice's: until it
// is on the backend the list holds every problem, so filter here as well.
export function bankItemsOfKind(items, kind) {
  return (items ?? []).filter((p) => p.kind === kind)
}

// Quiz content = {question, options[4], answer, explanation?, topic?}.
export function quizText(item) {
  return item?.content?.question || item?.statement || item?.title || ''
}

export function itemMeta(item) {
  const topic = item?.content?.topic || (item?.tags ?? []).join(', ')
  return [topic, item?.difficulty].filter(Boolean).join(' · ')
}

// ── Screening structure and question designer (SOW-13 B7) ───────────────────

export const QUESTION_TAGS = [
  { id: 'qa', label: 'QA' },
  { id: 'behavioral', label: 'Behavioural' },
]

export function parseScreeningStructure(structure) {
  const phases = structure?.phases ?? []
  const withSet = phases.find((p) => p.refs?.question_set)
  return {
    questionSetRef: withSet?.refs?.question_set ?? null,
    followups: structure?.followups !== false, // P5: on unless HR switched it off
  }
}

// The screening editor's draft for a saved structure. `ref` = the saved
// question set (loaded by the editor); `baseline` = {ref, items}, a set whose
// questions are still unchanged and is reused instead of saving a copy.
export function initialScreening(structure) {
  const parsed = parseScreeningStructure(structure)
  return {
    ref: parsed.questionSetRef,
    questions: [],
    followups: parsed.followups,
    baseline: null,
    loading: Boolean(parsed.questionSetRef),
    note: null,
  }
}

// One QA phase on HR's question set; `followups` only in AI mode (P5).
export function buildScreeningStructure({ questionSetRef, followups, mode }, base = null) {
  const out = {
    ...settingsOf(base),
    phases: [{ id: 'qa', kind: 'qa', refs: { question_set: questionSetRef } }],
  }
  if (mode === 'ai_led') out.followups = Boolean(followups)
  return out
}

const tagOf = (tag) => (tag === 'behavioral' ? 'behavioral' : 'qa')

export const newQuestion = (tag = 'qa') => ({ text: '', tag: tagOf(tag) })

// A bank question's own tag wins; an untagged one (older sets, the seed)
// takes its set's type.
export function questionsFromSet(set) {
  const tag = tagOf(set?.type)
  return (set?.questions ?? [])
    .map((q) => ({ text: String(q?.text ?? '').trim(), tag: q?.tag ? tagOf(q.tag) : tag }))
    .filter((q) => q.text)
}

// The case plan's interview questions ("Use AI-suggested questions"): every
// question of its qa phases, tagged by the phase's section.
export function planQuestions(plan) {
  return (plan?.phases ?? [])
    .filter((p) => p.kind === 'qa')
    .flatMap((p) => (p.questions ?? []).map((q) => ({
      text: String(q?.text ?? '').trim(),
      tag: tagOf(p.section),
    })))
    .filter((q) => q.text)
}

export function cleanQuestions(list) {
  return (list ?? [])
    .map((q) => ({ text: String(q?.text ?? '').trim(), tag: tagOf(q?.tag) }))
    .filter((q) => q.text)
}

export function sameQuestions(a, b) {
  const x = cleanQuestions(a)
  const y = cleanQuestions(b)
  return x.length === y.length && x.every((q, i) => q.text === y[i].text && q.tag === y[i].tag)
}

export function moveItem(list, index, delta) {
  const to = index + delta
  if (to < 0 || to >= list.length) return list
  const next = [...list]
  ;[next[index], next[to]] = [next[to], next[index]]
  return next
}

// POST /banks/question-sets body for one screening's questions. The set's
// type is "behavioral" only when every question is (B7: one QA type); each
// question keeps its own tag. The bank is shared by every HR user, so the
// name carries the position only — never the candidate (P11).
export function questionSetBody(questions, { position, language } = {}) {
  const clean = cleanQuestions(questions)
  return {
    name: ['Screening', position].filter(Boolean).join(' · ').slice(0, 255),
    type: clean.length && clean.every((q) => q.tag === 'behavioral') ? 'behavioral' : 'qa',
    language: language === 'vi' ? 'vi' : 'en',
    questions: clean.map((q) => ({
      text: q.text, must_ask: false, skippable: false, tag: q.tag === 'behavioral' ? 'behavioral' : 'qa',
    })),
  }
}

// ── Candidate card ───────────────────────────────────────────────────────────

// The PUT /interviews/{id}/candidate body: only the fields HR changed.
export function candidateChanges(form, current) {
  const body = {}
  const pairs = [['name', 'candidate_name'], ['email', 'candidate_email'], ['phone', 'candidate_phone']]
  for (const [field, key] of pairs) {
    const next = String(form?.[field] ?? '').trim()
    if (next !== String(current?.[key] ?? '').trim()) body[field] = next
  }
  return body
}

// ── Interviewers ─────────────────────────────────────────────────────────────

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

// Emails typed into the interviewers box (comma, semicolon, space or newline
// separated): lower-cased and unique; `invalid` lists what is not an email.
export function parseEmails(text) {
  const valid = []
  const invalid = []
  for (const raw of String(text ?? '').split(/[\s,;]+/)) {
    const email = raw.trim().toLowerCase()
    if (!email) continue
    if (!EMAIL.test(email)) invalid.push(raw.trim())
    else if (!valid.includes(email)) valid.push(email)
  }
  return { valid, invalid }
}

// ── Schedule field ───────────────────────────────────────────────────────────

const pad = (n) => String(n).padStart(2, '0')

// A datetime-local value ("2026-11-16T14:30", local time) for an ISO time or
// a Date; '' when there is none.
export function toLocalInput(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

// The ISO-8601 (UTC) time the API takes for a datetime-local value (read as
// local time); null when empty or invalid.
export function localInputToIso(value) {
  if (!value) return null
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? null : d.toISOString()
}

export function isFuture(iso, now = Date.now()) {
  return Boolean(iso) && new Date(iso).getTime() > now
}

export function formatWhen(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

// ── Reports ──────────────────────────────────────────────────────────────────

// "72/100" for a v2 report score (0-100), "3.6/5" for an old v1 overall score.
export function scoreLabel(report) {
  if (!report) return null
  if (report.score != null) return `${Math.round(Number(report.score))}/100`
  if (report.overall_score != null) return `${Number(report.overall_score).toFixed(1)}/5`
  return null
}

const VERDICTS = {
  pass: { label: 'Pass', tone: 'completed' },
  borderline: { label: 'Borderline', tone: 'scheduled' },
  fail: { label: 'Fail', tone: 'failed' },
}

export function verdict(hint) {
  return VERDICTS[hint] ?? null
}

// An OA result (§5.2: {quiz: {correct, total}, coding: [{title, passed,
// total}], score}) as short lines: "Quiz 7/10", "Two Sum 5/5 tests".
export function oaBreakdown(oa) {
  if (!oa) return []
  const lines = []
  if (oa.quiz?.total) lines.push(`Quiz ${oa.quiz.correct ?? 0}/${oa.quiz.total}`)
  for (const task of oa.coding ?? []) {
    lines.push(`${task.title || task.task_id || 'Task'} ${task.passed ?? 0}/${task.total ?? 0} tests`)
  }
  return lines
}

// The roll-up from POST /interviews/{id}/rollup: the report itself, or a
// case carrying it; null when the answer holds neither (reload instead).
export function rollupFrom(response) {
  if (!response || typeof response !== 'object') return null
  if (response.rollup_report) return response.rollup_report
  return 'summary' in response || 'recommendation' in response ? response : null
}

// A free-form report field (text, list or object) as one line of text.
export function asText(value) {
  if (value == null) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(asText).filter(Boolean).join('; ')
  if (typeof value === 'object') {
    return Object.entries(value).map(([k, v]) => `${humanize(k)}: ${asText(v)}`).join(' · ')
  }
  return String(value)
}

// What each integrity event kind means for HR (SOW-13 §5.3).
const INTEGRITY_LABELS = {
  tab_switch: 'Left the page',
  gaze_away: 'Looked away',
  multiple_faces: 'Another person in view',
  phone_detected: 'Phone in view',
  secondary_monitor: 'Second screen',
  device_change: 'Device change',
  key_shortcut: 'Shortcut',
}

export function integrityLabel(kind) {
  return INTEGRITY_LABELS[kind] ?? humanize(kind)
}

// {kind: n} → chips, most frequent first.
export function countChips(counts) {
  return Object.entries(counts ?? {})
    .filter(([, n]) => Number(n) > 0)
    .map(([kind, n]) => ({ kind, label: integrityLabel(kind), n: Number(n) }))
    .sort((a, b) => b.n - a.n || a.label.localeCompare(b.label))
}

// The "▶ mm:ss" label of a jump into a recording (minutes may pass 59).
export function formatSeek(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0))
  return `${pad(Math.floor(s / 60))}:${pad(s % 60)}`
}

export function formatDuration(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return '—'
  const s = Number(seconds)
  if (s < 60) return `${Number(s.toFixed(1))} s`
  return `${Math.floor(s / 60)} min ${pad(Math.round(s % 60))} s`
}

// Wall-clock time of a server epoch (seconds), "14:32:05".
export function formatClock(epochS) {
  if (epochS == null) return ''
  const d = new Date(Number(epochS) * 1000)
  if (Number.isNaN(d.getTime())) return ''
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// A frame's offset from the event start: "−3 s", "0 s", "+2 s".
export function formatOffset(ms) {
  const s = Math.round((Number(ms) || 0) / 1000)
  if (s > 0) return `+${s} s`
  if (s < 0) return `−${-s} s`
  return '0 s'
}

// The recording part an integrity event was placed on (P12), if any.
export function recordingFor(event, recordings) {
  if (!event?.recording_id) return null
  return (recordings ?? []).find((r) => String(r.id) === String(event.recording_id)) ?? null
}

// ── Errors ───────────────────────────────────────────────────────────────────

// The server's `detail`: a string, or FastAPI's 422 list of {loc, msg}.
export function detailText(detail) {
  if (!detail) return null
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((d) => d?.msg ?? String(d)).join('; ')
  return JSON.stringify(detail)
}

// A route this backend does not have yet (another SOW-13 slice): FastAPI's
// own 404 "Not Found", a 405, or a 501. A 404 with any other detail is a
// real "not found" (e.g. "Interview not found").
export function isUnavailable(err) {
  const status = err?.status
  return status === 501 || status === 405 || (status === 404 && err?.detail === 'Not Found')
}

export function errorText(err, what) {
  if (isUnavailable(err)) return `${what} is not available yet.`
  return err?.message || `${what} failed.`
}
