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
