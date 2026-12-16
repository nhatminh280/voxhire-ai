// Final-report labels (pure, unit-tested): the backend stores codes and a few fixed English tokens; the
// dictionaries label them (t('report.criteria.<key>'), t('report.modes.<mode>'), interviewer.scorecard.comp.*).
import { humanize } from './i18n.js'

// Criterion / competency keys the backend emits (orchestrator.COLUMNS, evaluator competencies)
export const CRITERIA = ['technical_depth', 'domain_knowledge', 'problem_solving', 'communication', 'collaboration', 'behavioural']
// The interviewer scorecard rating keys (InterviewerRoom COMPS)
export const RATINGS = ['communication', 'problem_solving', 'technical_depth', 'collaboration']
// PhaseSession.mode
export const MODES = ['proctored', 'ai_led', 'human_led']
// Fixed English tokens the backend writes into a report
export const NOT_SCORED = 'Not scored by the Inspector'
export const NOT_PROCTORED_NOTE = 'Not proctored.'

export const criterionLabel = (key, t, fallback) => (CRITERIA.includes(key) ? t(`report.criteria.${key}`) : fallback || humanize(key))
export const ratingLabel = (key, t) => (RATINGS.includes(key) ? t(`interviewer.scorecard.comp.${key}`) : criterionLabel(key, t))
export const modeLabel = (mode, t) => (MODES.includes(mode) ? t(`report.modes.${mode}`) : humanize(mode))

// The evidence-column comment of a question row: a not-asked row says so in the score column already.
export function itemComment(it, t) {
  if (it?.asked === false) return ''
  if (it?.comment === NOT_SCORED) return t('report.notScored')
  return it?.comment || ''
}

export const integrityNote = (note, t) => (note === NOT_PROCTORED_NOTE ? t('report.notProctored') : note)

// The Inspector's review of one OA coding task (#78), stored by the backend in report.oa.coding[i].ai_review next to
// the task's test result. Descriptive only: the runner's score stays the number of record. Null when the report has
// none for this task or it holds nothing to show; strings only, snippets with no code dropped.
const text = (v) => (typeof v === 'string' ? v.trim() : '')
export function codeReviewFor(report, taskId) {
  const rows = report?.oa?.coding
  const row = Array.isArray(rows) ? rows.find((c) => c && c.task_id === taskId) : null
  const r = row?.ai_review
  if (!r || typeof r !== 'object') return null
  const snippets = (Array.isArray(r.snippets) ? r.snippets : [])
    .filter((s) => s && typeof s.code === 'string' && s.code.trim())
    .map((s) => ({ code: s.code, note: text(s.note) }))
  const review = { approach: text(r.approach), quality: text(r.quality), failureCause: text(r.failure_cause), snippets }
  return review.approach || review.quality || review.failureCause || snippets.length ? review : null
}
