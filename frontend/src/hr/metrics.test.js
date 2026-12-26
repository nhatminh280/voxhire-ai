import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  byPosition, caseNeeds, funnel, hasFailedRound, integrityTotals, isDraft, isInProgress, kpis, NEED_CODES, needsYou,
  NO_POSITION, normPosition, positionsOf, upcoming, windowOf,
} from './metrics.js'

const NOW = new Date('2026-12-17T12:00:00Z')
const DAY = 86400e3
const at = (ms) => new Date(NOW.getTime() + ms).toISOString()
const TYPES = { 1: 'oa', 2: 'screening', 3: 'interview' }
let seq = 0
const ses = (order, state = 'not_set_up', extra = {}) => ({
  order, type: TYPES[order], state, hr_decision: null, score: null, started_at: null, scheduled_at: null,
  hr_decided_at: null, ...extra,
})
const mk = ({ created = at(-DAY), position = 'Backend Dev', completed = null, final = null, decided = null,
  sessions = [ses(1)], needs = [], integrity = { confirmed: 0, unreviewed: 0 }, name } = {}) => ({
  id: `c${++seq}`, candidate_name: name || `Cand ${seq}`, position, created_at: created, completed_at: completed,
  final_decision: final, decided_at: decided, needs_action: needs, integrity, sessions,
})
const F30 = { period: '30', position: '', now: NOW }

test('positions are normalised', () => {
  const ps = positionsOf([mk({ position: 'Backend Dev ' }), mk({ position: 'backend  dev' }), mk({ position: '' })])
  assert.equal(ps.length, 2)
  assert.deepEqual(ps[0], { key: 'backend dev', label: 'Backend Dev ', count: 2 })
  assert.equal(ps[1].key, NO_POSITION)
  assert.equal(normPosition(null), '')
  assert.equal(normPosition('  QA   Lead '), 'qa lead')
})

test('period boundaries', () => {
  const inside = mk({ created: at(-30 * DAY) })
  const before = mk({ created: at(-30 * DAY - 1) })
  const k = kpis([inside, before], F30)
  assert.equal(k.newCount, 1)
  assert.equal(k.newPrev, 1)
  assert.equal(kpis([inside, before], { ...F30, period: 'all' }).newPrev, null)
  const w = windowOf('7', NOW)
  assert.equal(w.from.getTime(), NOW.getTime() - 7 * DAY)
  assert.equal(w.prevFrom.getTime(), NOW.getTime() - 14 * DAY)
  assert.deepEqual(windowOf('all', NOW), { from: null, prevFrom: null, to: NOW })
})

test('in progress excludes drafts, failed rounds and completed cases', () => {
  const draft = mk({ sessions: [ses(1), ses(2, 'ready')] })
  const running = mk({ sessions: [ses(1, 'invited')] })
  const failed = mk({ sessions: [ses(1, 'done', { hr_decision: 'fail' })] })
  const reopened = mk({ final: 'hire', sessions: [ses(1, 'done', { hr_decision: 'pass' }), ses(2, 'invited')] })
  assert.equal(isDraft(draft), true)
  assert.equal(isInProgress(draft), false)
  assert.equal(isInProgress(running), true)
  assert.equal(hasFailedRound(failed), true)
  assert.equal(isInProgress(failed), false)
  assert.ok(caseNeeds(failed).includes('awaiting_close'))
  assert.equal(isInProgress(reopened), true)
  const k = kpis([draft, running, failed, reopened], F30)
  assert.equal(k.drafts, 1)
  assert.equal(k.inProgress, 2)
  assert.equal(k.hired, 0)
})

test('hired and rejected are counted by decision date', () => {
  const hired = mk({ created: at(-60 * DAY), final: 'hire', completed: at(-2 * DAY), decided: at(-2 * DAY) })
  const rejected = mk({ created: at(-5 * DAY), final: 'reject', completed: at(-1 * DAY), decided: at(-1 * DAY) })
  const old = mk({ created: at(-90 * DAY), final: 'hire', completed: at(-45 * DAY), decided: at(-45 * DAY) })
  const k = kpis([hired, rejected, old], F30)
  assert.equal(k.hired, 1)
  assert.equal(k.rejected, 1)
  assert.equal(k.hiredPrev, 1)
  assert.equal(k.offerRate, 0.5)
})

test('rates are null without a denominator', () => {
  const invited = mk({ sessions: [ses(1, 'invited')] })
  const k = kpis([invited], F30)
  assert.equal(k.offerRate, null)
  assert.equal(k.medianDaysToDecision, null)
  assert.equal(funnel([invited], F30).rounds[0].passRate, null)
  const done = (d) => mk({ created: at(-(d + 1) * DAY), final: 'hire', completed: at(-DAY), decided: at(-DAY) })
  assert.equal(kpis([done(2), done(4)], F30).medianDaysToDecision, null)
  assert.equal(kpis([done(2), done(4), done(10)], F30).medianDaysToDecision, 4)
})

test('funnel counts per round', () => {
  const cs = [
    mk({ sessions: [ses(1, 'done', { hr_decision: 'pass', started_at: at(-10 * DAY), hr_decided_at: at(-8 * DAY) }), ses(2, 'invited')] }),
    mk({ sessions: [ses(1, 'done', { hr_decision: 'fail', scheduled_at: at(-10 * DAY), hr_decided_at: at(-6 * DAY) })] }),
    mk({ sessions: [ses(1, 'in_progress')] }),
    mk({ sessions: [ses(1, 'skipped'), ses(2, 'done', { hr_decision: 'hold' })] }),
    mk({ sessions: [ses(1, 'canceled')] }),
  ]
  const f = funnel(cs, F30)
  assert.equal(f.cohort, 5)
  assert.deepEqual(f.rounds.map((r) => r.order), [1, 2, 3])
  const r1 = f.rounds[0]
  assert.deepEqual({ entered: r1.entered, passed: r1.passed, failed: r1.failed, waiting: r1.waiting, skipped: r1.skipped, canceled: r1.canceled, passRate: r1.passRate },
    { entered: 3, passed: 1, failed: 1, waiting: 1, skipped: 1, canceled: 1, passRate: 0.5 })
  assert.equal(r1.medianDays, 3)
  assert.equal(r1.type, 'oa')
  const r2 = f.rounds[1]
  assert.equal(r2.entered, 2)
  assert.equal(r2.waiting, 2) // invited + hold
  assert.equal(f.rounds[2].entered, 0)
})

test('funnel is a cohort', () => {
  const late = mk({ created: at(-40 * DAY), final: 'hire', completed: at(-DAY), decided: at(-DAY),
    sessions: [ses(1, 'done', { hr_decision: 'pass' })] })
  const f = funnel([late], F30)
  assert.equal(f.cohort, 0)
  assert.equal(f.rounds[0].passed, 0)
  assert.equal(f.hired, 0)
  assert.equal(funnel([late], { ...F30, period: 'all' }).hired, 1)
})

test('position filter narrows the figures', () => {
  const a = mk({ position: 'Backend Dev', sessions: [ses(1, 'invited')] })
  const b = mk({ position: 'QA', sessions: [ses(1, 'invited')] })
  assert.equal(kpis([a, b], { ...F30, position: 'qa' }).newCount, 1)
  assert.equal(funnel([a, b], { ...F30, position: 'backend dev' }).rounds[0].entered, 1)
})

test('byPosition aggregates the cohort', () => {
  const rows = byPosition([
    mk({ position: 'Backend Dev', sessions: [ses(1, 'done', { hr_decision: 'pass', score: 80 }), ses(2, 'done', { score: null })] }),
    mk({ position: 'backend dev', sessions: [ses(1, 'done', { hr_decision: 'pass', score: 70 }), ses(2, 'invited')] }),
    mk({ position: 'QA', final: 'reject', completed: at(-DAY), decided: at(-DAY) }),
    mk({ position: 'QA', created: at(-60 * DAY) }),
  ], { period: '30', now: NOW })
  assert.equal(rows.length, 2)
  assert.equal(rows[0].key, 'backend dev')
  assert.equal(rows[0].candidates, 2)
  assert.equal(rows[0].avgScore, 75)
  assert.equal(rows[0].inProgress, 2)
  assert.equal(rows[1].candidates, 1)
  assert.equal(rows[1].rejected, 1)
  assert.equal(rows[1].offerRate, 0)
  assert.equal(rows[1].avgScore, null)
})

test('integrityTotals sums the cohort', () => {
  const t = integrityTotals([
    mk({ integrity: { confirmed: 1, unreviewed: 2 } }),
    mk({ integrity: { confirmed: 3, unreviewed: 0 } }),
    mk({ created: at(-60 * DAY), integrity: { confirmed: 5, unreviewed: 5 } }),
  ], F30)
  assert.deepEqual(t, { confirmed: 4, unreviewed: 2 })
})

test('needsYou ignores filters', () => {
  const n = needsYou([
    mk({ created: at(-200 * DAY), needs: ['evaluation_pending', 'expired'] }),
    mk({ position: 'QA', needs: ['evaluation_pending'] }),
    mk({ sessions: [ses(1, 'done', { hr_decision: 'fail' })] }),
  ])
  assert.deepEqual(Object.keys(n), NEED_CODES)
  assert.equal(n.evaluation_pending, 2)
  assert.equal(n.expired, 1)
  assert.equal(n.awaiting_close, 1)
  assert.equal(n.decision_missing, 0)
})

test('upcoming lists the next 7 days', () => {
  const soon = mk({ name: 'Soon', sessions: [ses(1, 'invited', { scheduled_at: at(3600e3) })] })
  const later = mk({ sessions: [ses(1, 'invited', { scheduled_at: at(8 * DAY) })] })
  const past = mk({ sessions: [ses(1, 'invited', { scheduled_at: at(-3600e3) })] })
  const sooner = mk({ name: 'Sooner', sessions: [ses(2, 'invited', { scheduled_at: at(600e3) })] })
  const u = upcoming([soon, later, past, sooner], NOW)
  assert.deepEqual(u.map((x) => x.name), ['Sooner', 'Soon'])
  assert.deepEqual(u[0], { case_id: sooner.id, name: 'Sooner', order: 2, type: 'screening', at: at(600e3) })
  assert.equal(upcoming([soon, sooner], NOW, { max: 1 }).length, 1)
})

test('empty and partial cases', () => {
  const bare = mk({ sessions: [], created: null })
  for (const cs of [[], [bare]]) {
    const k = kpis(cs, F30)
    assert.equal(k.newCount, 0)
    assert.equal(k.inProgress, 0)
    assert.equal(k.offerRate, null)
    assert.equal(k.medianDaysToDecision, null)
    const f = funnel(cs, F30)
    assert.equal(f.rounds.length, 3)
    assert.equal(f.rounds[0].passRate, null)
    assert.equal(f.rounds[0].medianDays, null)
    assert.deepEqual(integrityTotals(cs, F30), { confirmed: 0, unreviewed: 0 })
    assert.deepEqual(upcoming(cs, NOW), [])
  }
  assert.equal(isDraft(bare), true)
  assert.deepEqual(caseNeeds({ ...bare, needs_action: undefined }), [])
})

test('the "no position" filter keeps only cases without a position', () => {
  const cs = [mk({ position: 'QA' }), mk({ position: 'QA' }), mk({ position: '' }), mk({ position: '  ' })]
  assert.equal(kpis(cs, { ...F30, position: NO_POSITION }).newCount, 2)
  assert.equal(kpis(cs, { ...F30, position: '' }).newCount, 4)
  assert.deepEqual(byPosition(cs, { period: '30', now: NOW }).map((r) => [r.key, r.candidates]), [['qa', 2], [NO_POSITION, 2]])
})
