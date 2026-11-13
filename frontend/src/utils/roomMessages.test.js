// Room-message dispatch contract tests (P11, decision Q14).
//
// NOTE (Q14 deviation): the plan suggested vitest; these run on Node's
// built-in node:test instead — zero new dependencies, no install step, and
// scripts/run_tests.sh runs them on any machine with the pinned Node ≥ 20.
// The assertions pin the same contract (see .local/docs/data-protocol.md):
// known message types map to exactly one state transition each, unknown
// types leave the state untouched (same reference).

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  TRANSCRIPT_CAP,
  appendTranscriptTurn,
  applyProgress,
  nowAsking,
  sidebarFromProgress,
  applyProctorCount,
  initialProctorCount,
  applyPhaseEvent,
  applyProblemEvent,
  clockOffset,
  initialPhaseProgress,
  markProblemSubmitted,
  mergeBackfill,
  restoreProblemState,
  secondsLeft,
  phasesFromOutline,
} from './roomMessages.js'

function phaseMsg(over = {}) {
  return {
    type: 'ui:phase_changed',
    event: 'ask',
    phase_id: 'ph-quiz',
    phase_kind: 'quiz',
    phase_title: 'Knowledge checks',
    question_id: 'quiz-1',
    question_index: 1,
    question_total: 5,
    ...over,
  }
}

describe('applyPhaseEvent', () => {
  it('ask sets the indicator and marks the question in progress', () => {
    const next = applyPhaseEvent(initialPhaseProgress(), phaseMsg())
    assert.deepEqual(next, {
      qNum: 1,
      qTotal: 5,
      currentPhaseId: 'ph-quiz',
      questionStates: { 'quiz-1': 'asked' },
      finished: false,
    })
  })

  it('answered resolves the question and keeps the indicator', () => {
    let p = applyPhaseEvent(initialPhaseProgress(), phaseMsg())
    p = applyPhaseEvent(p, phaseMsg({ event: 'answered' }))
    assert.equal(p.questionStates['quiz-1'], 'answered')
    assert.equal(p.qNum, 1)
    assert.equal(p.finished, false)
  })

  it('skipped marks the question skipped; answered never regresses', () => {
    let p = applyPhaseEvent(initialPhaseProgress(), phaseMsg())
    p = applyPhaseEvent(p, phaseMsg({ event: 'skipped' }))
    assert.equal(p.questionStates['quiz-1'], 'skipped')
    // A late answered→skipped repeat must not un-answer.
    p = applyPhaseEvent(p, phaseMsg({ event: 'answered' }))
    p = applyPhaseEvent(p, phaseMsg({ event: 'skipped' }))
    assert.equal(p.questionStates['quiz-1'], 'answered')
  })

  it('reprompted refreshes numbers but not the question state', () => {
    let p = applyPhaseEvent(initialPhaseProgress(), phaseMsg())
    p = applyPhaseEvent(p, phaseMsg({ event: 'reprompted', question_index: 2 }))
    assert.equal(p.qNum, 2)
    assert.equal(p.questionStates['quiz-1'], 'asked')
  })

  it('exhausted finishes without touching questions', () => {
    let p = applyPhaseEvent(initialPhaseProgress(), phaseMsg())
    p = applyPhaseEvent(p, phaseMsg({ event: 'answered' }))
    p = applyPhaseEvent(p, phaseMsg({ event: 'exhausted' }))
    assert.equal(p.finished, true)
    assert.equal(p.questionStates['quiz-1'], 'answered')
  })

  it('ignores unknown events and non-phase messages (same reference)', () => {
    const p = initialPhaseProgress()
    assert.equal(applyPhaseEvent(p, phaseMsg({ event: 'mystery' })), p)
    assert.equal(applyPhaseEvent(p, { type: 'ui:transcript' }), p)
    assert.equal(applyPhaseEvent(p, null), p)
  })

  it('ask without a question_id changes nothing', () => {
    const p = initialPhaseProgress()
    assert.equal(applyPhaseEvent(p, phaseMsg({ question_id: null })), p)
  })
})

describe('appendTranscriptTurn', () => {
  const finalMsg = (over = {}) => ({
    type: 'ui:transcript',
    role: 'candidate',
    text: 'An answer.',
    ts: 1000,
    final: true,
    ...over,
  })

  it('appends a final turn and normalizes the role', () => {
    const entries = appendTranscriptTurn([], finalMsg())
    assert.deepEqual(entries, [{ role: 'candidate', text: 'An answer.', ts: 1000 }])
    assert.deepEqual(
      appendTranscriptTurn(entries, finalMsg({ role: 'agent', text: 'Good.' })),
      [
        { role: 'candidate', text: 'An answer.', ts: 1000 },
        { role: 'agent', text: 'Good.', ts: 1000 },
      ],
    )
  })

  it('carries the optional tags only when present', () => {
    const tagged = appendTranscriptTurn(
      [], finalMsg({ phase_id: 'ph-qa', question_id: 'qa-1' }),
    )[0]
    assert.equal(tagged.phaseId, 'ph-qa')
    assert.equal(tagged.questionId, 'qa-1')
    const plain = appendTranscriptTurn([], finalMsg())[0]
    assert.equal('phaseId' in plain, false)
    assert.equal('questionId' in plain, false)
  })

  it("carries the skip attribution 'by' only when present (P12)", () => {
    const skipped = appendTranscriptTurn(
      [], finalMsg({ role: 'agent', text: 'Moving on.', by: 'hr' }),
    )[0]
    assert.equal(skipped.by, 'hr')
    // Non-skip / pre-P12 turns stay byte-identical — no by key at all.
    const plain = appendTranscriptTurn([], finalMsg())[0]
    assert.equal('by' in plain, false)
  })

  it("passes 'hr' through; unknown roles coerce to candidate (P14)", () => {
    // The observer's sidecar turns land as role 'hr' (P14 tier 2) — a
    // first-class role for the HR label, never coerced away.
    const hr = appendTranscriptTurn(
      [], finalMsg({ role: 'hr', text: "Let's pause." }),
    )[0]
    assert.equal(hr.role, 'hr')
    assert.equal(hr.text, "Let's pause.")
    // Version skew: an older worker never sends 'hr'; a newer one may send
    // a role this build does not know — coerce to candidate, never drop.
    const future = appendTranscriptTurn([], finalMsg({ role: 'moderator' }))[0]
    assert.equal(future.role, 'candidate')
  })

  it('trims padded text and skips blank finals (backend parity)', () => {
    assert.deepEqual(
      appendTranscriptTurn([], finalMsg({ text: '  Hi.  ' })),
      [{ role: 'candidate', text: 'Hi.', ts: 1000 }],
    )
    // The backend skips all-blank content when persisting — the live list
    // must too, or the turn renders once and never dedupes.
    const blank = []
    assert.equal(appendTranscriptTurn(blank, finalMsg({ text: '   ' })), blank)
  })

  it('ignores interim turns and other message types', () => {
    assert.deepEqual(appendTranscriptTurn([], finalMsg({ final: false })), [])
    assert.deepEqual(appendTranscriptTurn([], { type: 'ui:phase_changed' }), [])
  })

  it(`caps the list at ${TRANSCRIPT_CAP} keeping the newest`, () => {
    let entries = []
    for (let i = 0; i < TRANSCRIPT_CAP + 10; i++) {
      entries = appendTranscriptTurn(entries, finalMsg({ ts: i, text: `t${i}` }))
    }
    assert.equal(entries.length, TRANSCRIPT_CAP)
    assert.equal(entries[0].text, 't10')
    assert.equal(entries[entries.length - 1].text, `t${TRANSCRIPT_CAP + 9}`)
  })
})

describe('mergeBackfill', () => {
  const turn = (role, content, ts, extra = {}) => ({ role, content, ts, ...extra })

  it('maps backend history turns to entries', () => {
    const merged = mergeBackfill([], [
      turn('agent', 'Welcome.', 1),
      turn('candidate', 'Hi.', 2, { phase_id: 'ph-qa', question_id: 'qa-1' }),
      { role: 'agent', content: '   ' }, // blank content dropped
    ])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'candidate', text: 'Hi.', ts: 2, phaseId: 'ph-qa', questionId: 'qa-1' },
    ])
  })

  it("maps the skip attribution 'by' from persisted turns (P12)", () => {
    const merged = mergeBackfill([], [
      turn('agent', 'Moving on.', 3, { kind: 'skip', by: 'engine' }),
    ])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Moving on.', ts: 3, by: 'engine' },
    ])
    // Pre-P12 turns have no by — the key must stay absent, not null.
    const legacy = mergeBackfill([], [turn('agent', 'Welcome.', 1)])[0]
    assert.equal('by' in legacy, false)
  })

  it('dedupes live turns already persisted (same role|ts|text)', () => {
    const live = [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'candidate', text: 'Hi.', ts: 2 },
    ]
    const merged = mergeBackfill(live, [turn('agent', 'Welcome.', 1)])
    assert.deepEqual(merged, live)
  })

  it("maps an hr history turn and dedupes it against the live list (P14)", () => {
    // The sidecar-flushed observer turns come back from the backend as
    // role 'hr' — mapped through, and deduped against the live hr entry on
    // the same role|ts|text key.
    const live = appendTranscriptTurn([], {
      type: 'ui:transcript', role: 'hr', text: "Let's pause.", ts: 9, final: true,
    })
    const merged = mergeBackfill(live, [
      turn('agent', 'Welcome.', 1),
      turn('hr', "Let's pause.", 9),
    ])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'hr', text: "Let's pause.", ts: 9 },
    ])
  })

  it('coerces unknown backfill roles to candidate (version skew)', () => {
    // Same coercion as the live path: a newer worker may persist a role
    // this build does not know — coerce to candidate so the dedupe key
    // stays stable, never drop the turn.
    const merged = mergeBackfill([], [
      turn('agent', 'Welcome.', 1),
      turn('moderator', 'Future role.', 2),
    ])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'candidate', text: 'Future role.', ts: 2 },
    ])
  })

  it('keeps live-only turns after the backfill', () => {
    const live = [{ role: 'candidate', text: 'Newer.', ts: 5 }]
    const merged = mergeBackfill(live, [turn('agent', 'Welcome.', 1)])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'candidate', text: 'Newer.', ts: 5 },
    ])
  })

  it('dedupes a padded live turn against the same untrimmed backfill turn', () => {
    // The worker publishes finals verbatim; STT finals and LLM replies can
    // carry edge whitespace. Both sides must normalize identically or the
    // role|ts|text key never matches and the turn renders twice.
    const live = appendTranscriptTurn([], {
      type: 'ui:transcript', role: 'candidate', text: ' Hi. ', ts: 7, final: true,
    })
    const merged = mergeBackfill(live, [turn('candidate', ' Hi. ', 7)])
    assert.deepEqual(merged, [{ role: 'candidate', text: 'Hi.', ts: 7 }])
  })

  it('drops duplicate rows inside the backfill (at-least-once flush)', () => {
    // A timed-out flush POST can leave the same turn twice in the backend
    // history — the merged list must be duplicate-free on its own.
    const merged = mergeBackfill([], [
      turn('agent', 'Welcome.', 1),
      turn('agent', 'Welcome.', 1),
      turn('candidate', 'Hi.', 2),
    ])
    assert.deepEqual(merged, [
      { role: 'agent', text: 'Welcome.', ts: 1 },
      { role: 'candidate', text: 'Hi.', ts: 2 },
    ])
  })

  it(`caps at ${TRANSCRIPT_CAP} keeping the newest`, () => {
    const history = []
    for (let i = 0; i < TRANSCRIPT_CAP + 5; i++) history.push(turn('agent', `h${i}`, i))
    const merged = mergeBackfill([{ role: 'candidate', text: 'live', ts: 9999 }], history)
    assert.equal(merged.length, TRANSCRIPT_CAP)
    assert.deepEqual(merged[merged.length - 1], { role: 'candidate', text: 'live', ts: 9999 })
  })

  it('handles a missing/failed backfill payload', () => {
    const live = [{ role: 'agent', text: 'Welcome.', ts: 1 }]
    assert.equal(mergeBackfill(live, null), live)
    assert.equal(mergeBackfill(live, undefined), live)
  })
})

describe('multi-problem coding part (issue #7)', () => {
  const P0 = { title: 'Two Sum', mode: 'dsa' }
  const P1 = { title: 'Parens', mode: 'dsa' }
  const problemMsg = (over = {}) => ({
    type: 'ui:problem', index: 0, total: 2, deadline: 1000, problem: P0, ...over,
  })

  it('ui:problem opens a problem; a new index resets the warning', () => {
    let s = applyProblemEvent(null, problemMsg())
    assert.equal(s.index, 0)
    assert.equal(s.total, 2)
    assert.equal(s.problem, P0)
    s = applyProblemEvent(s, { type: 'ui:timer_warning', phase: 'coding' })
    assert.equal(s.warn, true)
    s = applyProblemEvent(s, problemMsg({ index: 1, deadline: 2000, problem: P1 }))
    assert.equal(s.index, 1)
    assert.equal(s.deadline, 2000)
    assert.equal(s.warn, false)
  })

  it('a rejoin re-sends the same index: warning and submit state kept', () => {
    let s = applyProblemEvent(null, problemMsg())
    s = applyProblemEvent(s, { type: 'ui:timer_warning', phase: 'project' })
    s = markProblemSubmitted(s, 0)
    const again = applyProblemEvent(s, problemMsg({ problem: undefined }))
    assert.equal(again.warn, true)
    assert.deepEqual(again.submitted, [0])
    assert.equal(again.problem, P0)
  })

  it('timer_warning only recolors the coding timer', () => {
    const s = applyProblemEvent(null, problemMsg())
    assert.equal(applyProblemEvent(s, { type: 'ui:timer_warning', phase: 'qa' }), s)
    assert.equal(applyProblemEvent(s, { type: 'ui:timer_warning', phase: 'quiz' }), s)
    // No open problem (legacy session): a warning changes nothing.
    assert.equal(applyProblemEvent(null, { type: 'ui:timer_warning', phase: 'coding' }), null)
  })

  it('ignores malformed and unrelated messages (same reference)', () => {
    const s = applyProblemEvent(null, problemMsg())
    assert.equal(applyProblemEvent(s, problemMsg({ index: -1 })), s)
    assert.equal(applyProblemEvent(s, problemMsg({ index: 1.5 })), s)
    assert.equal(applyProblemEvent(s, { type: 'ui:transcript' }), s)
  })

  it('markProblemSubmitted locks only that problem, once', () => {
    let s = applyProblemEvent(null, problemMsg())
    s = markProblemSubmitted(s, 0)
    assert.deepEqual(s.submitted, [0])
    assert.equal(markProblemSubmitted(s, 0), s)
    assert.equal(markProblemSubmitted(null, 0), null)
  })

  it('restoreProblemState rebuilds the open problem after a reload (F6)', () => {
    const detail = {
      current_problem_index: 1,
      problem_deadline: 1900,
      server_now: 1000,
      assignment: { problems: [P0, P1] },
      assignment_result: { problems: [{ code: 'x' }, null] },
    }
    const s = restoreProblemState(detail, 1_000_000) // client clock == server
    assert.equal(s.index, 1)
    assert.equal(s.total, 2)
    assert.equal(s.problem, P1)
    assert.deepEqual(s.submitted, [0])
    assert.equal(secondsLeft(s, 1_000_000), 900)
    // Legacy session: no open problem.
    assert.equal(restoreProblemState({ current_problem_index: null }), null)
  })

  it('two machines with different clocks show the same time left (F5)', () => {
    const msg = problemMsg({ deadline: 1900, server_now: 1000 })
    // Machine A: clock right. Machine B: 5 minutes fast.
    const atA = 1000 * 1000
    const atB = atA + 300_000
    const sA = { ...applyProblemEvent(null, msg), offset: clockOffset(1000, atA) }
    const sB = { ...applyProblemEvent(null, msg), offset: clockOffset(1000, atB) }
    assert.equal(secondsLeft(sA, atA + 10_000), 890)
    assert.equal(secondsLeft(sB, atB + 10_000), 890)
  })

  it('secondsLeft: null without a deadline, never negative', () => {
    assert.equal(secondsLeft(null), null)
    const s = applyProblemEvent(null, problemMsg({ deadline: null }))
    assert.equal(secondsLeft(s), null)
    const past = { ...applyProblemEvent(null, problemMsg({ deadline: 10 })), offset: 0 }
    assert.equal(secondsLeft(past, 20_000), 0)
  })
})

describe('phasesFromOutline', () => {
  it('labels questions by global position, never by their text', () => {
    const phases = phasesFromOutline([
      { id: 'p1', kind: 'qa', title: 'Backend', question_ids: ['q1', 'q2'] },
      { id: 'p2', kind: 'qa', title: 'Behaviour', question_ids: ['q3'] },
    ])
    assert.deepEqual(phases[1].questions, [{ id: 'q3', text: 'Question 3' }])
    assert.equal(phases[0].title, 'Backend')
  })

  it('uses the Vietnamese label for a vi session', () => {
    const [phase] = phasesFromOutline([{ id: 'p', kind: 'qa', title: 'T', question_ids: ['a'] }], 'vi')
    assert.equal(phase.questions[0].text, 'Câu 1')
  })

  it('returns no phases without an outline', () => {
    assert.deepEqual(phasesFromOutline(undefined), [])
  })
})

describe('ui:proctor_count', () => {
  it('takes the worker count and the newest kind', () => {
    const s = applyProctorCount(initialProctorCount(), {
      type: 'ui:proctor_count', count: 2, kind: 'tab_switch',
    })
    assert.deepEqual(s, { count: 2, kind: 'tab_switch' })
  })

  it('ignores a leftover max / ending from an older worker', () => {
    const s = applyProctorCount(initialProctorCount(), {
      type: 'ui:proctor_count', count: 5, max: 5, kind: 'phone_detected', ending: true,
    })
    assert.deepEqual(s, { count: 5, kind: 'phone_detected' })
  })

  it('ignores other types and malformed counts (same reference)', () => {
    const s0 = initialProctorCount()
    assert.equal(applyProctorCount(s0, { type: 'ui:transcript' }), s0)
    assert.equal(applyProctorCount(s0, { type: 'ui:proctor_count', count: 'x' }), s0)
    assert.equal(applyProctorCount(s0, { type: 'ui:proctor_count', count: -1 }), s0)
  })

  it('keeps the known kind when a message omits it', () => {
    const s1 = applyProctorCount(initialProctorCount(), { type: 'ui:proctor_count', count: 1, kind: 'gaze_away' })
    const s2 = applyProctorCount(s1, { type: 'ui:proctor_count', count: 2 })
    assert.equal(s2.kind, 'gaze_away')
  })
})

describe('ui:progress (Orchestrator sessions)', () => {
  const msg = {
    type: 'ui:progress',
    phase: 'qa',
    parts: [
      { phase: 'quiz', status: 'done', index: null, total: 2 },
      { phase: 'qa', status: 'current', index: 2, total: 3 },
      { phase: 'project', status: 'upcoming', index: null, total: 1 },
    ],
    accepts_hr_questions: true,
  }

  it('keeps the parts and ignores other types (same reference)', () => {
    const s0 = null
    assert.equal(applyProgress(s0, { type: 'ui:transcript' }), s0)
    const s = applyProgress(null, msg)
    assert.equal(s.phase, 'qa')
    assert.deepEqual(s.parts[1], { phase: 'qa', status: 'current', index: 2, total: 3 })
    assert.equal(s.accepts_hr_questions, true)
  })

  it('renders numbered rows in the session language, current one asked', () => {
    const { phases, progress } = sidebarFromProgress(applyProgress(null, msg), 'vi')
    assert.deepEqual(phases.map((p) => [p.id, p.kind, p.title]), [
      ['quiz', 'quiz', 'Trắc nghiệm'], ['qa', 'qa', 'Hỏi đáp'], ['project', 'coding', 'Lập trình'],
    ])
    assert.equal(phases[1].questions[0].text, 'Câu 1')
    assert.equal(progress.currentPhaseId, 'qa')
    assert.deepEqual(progress.questionStates, {
      'quiz-1': 'answered', 'quiz-2': 'answered', 'qa-1': 'answered', 'qa-2': 'asked',
    })
    assert.equal(sidebarFromProgress(applyProgress(null, msg), 'en').phases[1].questions[0].text, 'Question 1')
  })

  it('now asking: the current part and its question number', () => {
    assert.deepEqual(nowAsking({ progress: applyProgress(null, msg) }), { kind: 'qa', index: 2, total: 3 })
    assert.equal(nowAsking({ progress: { parts: [{ phase: 'qa', status: 'done' }] } }), null)
  })

  it('now asking from the question engine (en)', () => {
    const phaseProgress = { qNum: 3, qTotal: 5, currentPhaseId: 'p2', finished: false }
    assert.deepEqual(
      nowAsking({ phaseProgress, planPhases: [{ id: 'p2', kind: 'quiz' }] }),
      { kind: 'quiz', index: 3, total: 5 },
    )
    assert.equal(nowAsking({ phaseProgress: { ...phaseProgress, finished: true } }), null)
    assert.equal(nowAsking({ phaseProgress: { qNum: 0, currentPhaseId: null } }), null)
  })
})
