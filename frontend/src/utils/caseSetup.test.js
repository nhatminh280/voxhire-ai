import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  asText, bankItemsOfKind, bankRef, buildOaStructure, buildScreeningStructure, canCancel,
  candidateChanges, canReschedule, cleanQuestions, countChips, defaultPhase, detailText,
  errorText, finalDecision, formatClock, formatDuration, formatOffset, formatSeek, hasOaItems,
  hasResults, hrDecision, initialScreening, integrityLabel, isFuture, isPicked, isUnavailable,
  localInputToIso, moveItem, needsInterviewers, oaBreakdown, oaTotalMinutes, panelKind,
  parseEmails, parseOaStructure, parseRef, parseScreeningStructure, phaseStatus, planQuestions,
  questionSetBody, questionsFromSet, quizText, recordingFor, rollupFrom, sameQuestions,
  scoreLabel, toggleRef, toLocalInput, verdict,
} from './caseSetup.js'

const phase = (n, status, decision = null, extra = {}) => ({
  phase: n, session: { id: `s${n}`, status, ...extra }, hr: { decision },
})

describe('phase status and decisions', () => {
  it('labels every session status the stepper shows', () => {
    assert.equal(phaseStatus({ status: 'draft' }).label, 'Not set up')
    assert.equal(phaseStatus(null).label, 'Not set up')
    assert.equal(phaseStatus({ status: 'in_progress' }).label, 'In progress')
    assert.equal(phaseStatus({ status: 'evaluating' }).label, 'Evaluating')
    assert.equal(phaseStatus({ status: 'completed' }).label, 'Completed')
    assert.equal(phaseStatus({ status: 'canceled' }).label, 'Canceled')
    assert.equal(phaseStatus({ status: 'some_new_state' }).label, 'Some new state')
  })

  it('gives a scheduled phase its start time', () => {
    const s = phaseStatus({ status: 'scheduled', scheduled_at: '2026-11-16T07:30:00Z' })
    assert.equal(s.label, 'Scheduled')
    assert.equal(s.at, '2026-11-16T07:30:00Z')
    assert.equal(phaseStatus({ status: 'completed', scheduled_at: 'x' }).at, null)
  })

  it('labels HR and final decisions', () => {
    assert.equal(hrDecision('pass').done, 'Passed')
    assert.equal(hrDecision('fail').done, 'Failed')
    assert.equal(hrDecision('hold').done, 'On hold')
    assert.equal(hrDecision(null), null)
    assert.equal(finalDecision('hire').label, 'Hire')
    assert.equal(finalDecision('reject').label, 'Reject')
    assert.equal(finalDecision('nope'), null)
  })

  it('opens on the first phase that is not completed and passed', () => {
    assert.equal(defaultPhase([phase(1, 'draft'), phase(2, 'draft'), phase(3, 'draft')]), 1)
    assert.equal(defaultPhase([phase(2, 'draft'), phase(1, 'completed', 'pass'), phase(3, 'draft')]), 2)
    // completed but not evaluated yet: HR still has to decide on it
    assert.equal(defaultPhase([phase(1, 'completed'), phase(2, 'draft')]), 1)
    assert.equal(defaultPhase([phase(1, 'completed', 'fail'), phase(2, 'draft')]), 1)
    assert.equal(defaultPhase([phase(1, 'completed', 'pass'), phase(2, 'completed', 'pass'),
      phase(3, 'completed', 'pass')]), 3)
    assert.equal(defaultPhase([]), 1)
  })

  it('knows what HR may do in each status', () => {
    assert.ok(canReschedule({ status: 'scheduled' }))
    assert.ok(canReschedule({ status: 'canceled' }))
    assert.ok(!canReschedule({ status: 'draft' }))
    assert.ok(!canReschedule({ status: 'completed' }))
    assert.ok(canCancel({ status: 'scheduled' }))
    assert.ok(!canCancel({ status: 'canceled' }))
    assert.ok(hasResults({ status: 'evaluating' }))
    assert.ok(!hasResults({ status: 'in_progress' }))
  })

  it('picks the panel by session type and asks for interviewers when a human leads', () => {
    assert.equal(panelKind({ phase: 1, session: { type: 'oa' } }), 'oa')
    assert.equal(panelKind({ phase: 2 }), 'screening')
    assert.equal(panelKind({ phase: 3, session: { type: 'technical' } }), 'interview')
    assert.ok(needsInterviewers({ phase: 3, session: { type: 'technical', mode: 'human_led' } }))
    assert.ok(needsInterviewers({ phase: 2, session: { type: 'screening', mode: 'human_led' } }))
    assert.ok(!needsInterviewers({ phase: 2, session: { type: 'screening', mode: 'ai_led' } }))
    assert.ok(!needsInterviewers({ phase: 1, session: { type: 'oa', mode: 'proctored' } }))
  })
})

describe('bank refs and the OA structure', () => {
  const q1 = { id: 'aaa', version: 3, kind: 'quiz' }
  const q2 = { id: 'bbb', version: 1, kind: 'quiz' }

  it('uses the backend "id@version" ref form', () => {
    assert.equal(bankRef(q1), 'aaa@3')
    assert.deepEqual(parseRef('aaa@3'), { id: 'aaa', version: 3 })
    assert.deepEqual(parseRef('aaa'), { id: 'aaa', version: null })
  })

  it('toggles items, keeping the saved version of an item that stays picked', () => {
    let refs = ['aaa@2']
    assert.ok(isPicked(refs, q1))
    refs = toggleRef(refs, q2)
    assert.deepEqual(refs, ['aaa@2', 'bbb@1'])
    refs = toggleRef(refs, q1)
    assert.deepEqual(refs, ['bbb@1'])
    assert.deepEqual(toggleRef(refs, q1), ['bbb@1', 'aaa@3'])
  })

  it('builds the OA structure, leaving an empty part out', () => {
    const oa = { quiz: { minutes: '20', refs: ['aaa@3'] }, coding: { minutes: 45, refs: [] } }
    assert.deepEqual(buildOaStructure(oa), {
      phases: [{ id: 'quiz', kind: 'quiz', minutes: 20, refs: { problems: ['aaa@3'] } }],
    })
    assert.equal(oaTotalMinutes(oa), 20)
    assert.ok(hasOaItems(oa))
    assert.ok(!hasOaItems({ quiz: { refs: [] }, coding: { refs: [] } }))
  })

  it('keeps the saved structure settings and clamps minutes', () => {
    const base = { version: 1, integrity_notice: 'off', phases: [{ id: 'old', kind: 'qa' }] }
    const oa = { quiz: { minutes: 0, refs: ['a@1'] }, coding: { minutes: 999, refs: ['b@2'] } }
    assert.deepEqual(buildOaStructure(oa, base), {
      version: 1,
      integrity_notice: 'off',
      phases: [
        { id: 'quiz', kind: 'quiz', minutes: 15, refs: { problems: ['a@1'] } },
        { id: 'coding', kind: 'coding', minutes: 240, refs: { problems: ['b@2'] } },
      ],
    })
  })

  it('parses a saved OA structure back, with defaults for a missing part', () => {
    const saved = buildOaStructure({ quiz: { minutes: 10, refs: ['a@1'] }, coding: { refs: [] } })
    assert.deepEqual(parseOaStructure(saved), {
      quiz: { minutes: 10, refs: ['a@1'] },
      coding: { minutes: 45, refs: [] },
    })
    assert.deepEqual(parseOaStructure(null).quiz, { minutes: 15, refs: [] })
  })

  it('filters bank rows by kind and reads quiz content', () => {
    const rows = [{ kind: 'quiz' }, { kind: 'dsa' }, { kind: 'quiz' }]
    assert.equal(bankItemsOfKind(rows, 'quiz').length, 2)
    assert.equal(quizText({ title: 'T', statement: 'S', content: { question: 'Q?' } }), 'Q?')
    assert.equal(quizText({ title: 'T', statement: 'S' }), 'S')
  })
})

describe('screening structure and questions', () => {
  it('builds one QA phase with follow-ups only in AI mode', () => {
    assert.deepEqual(
      buildScreeningStructure({ questionSetRef: 'qs@1', followups: true, mode: 'ai_led' }),
      { phases: [{ id: 'qa', kind: 'qa', refs: { question_set: 'qs@1' } }], followups: true },
    )
    const human = buildScreeningStructure({ questionSetRef: 'qs@1', followups: true, mode: 'human_led' })
    assert.equal('followups' in human, false)
  })

  it('reads the question set ref and the follow-up switch (default on)', () => {
    const saved = buildScreeningStructure({ questionSetRef: 'qs@2', followups: false, mode: 'ai_led' })
    assert.deepEqual(parseScreeningStructure(saved), { questionSetRef: 'qs@2', followups: false })
    assert.deepEqual(parseScreeningStructure(null), { questionSetRef: null, followups: true })
  })

  it('starts the screening draft from the saved structure', () => {
    const saved = buildScreeningStructure({ questionSetRef: 'qs@2', followups: false, mode: 'ai_led' })
    assert.deepEqual(initialScreening(saved), {
      ref: 'qs@2', questions: [], followups: false, baseline: null, loading: true, note: null,
    })
    assert.equal(initialScreening(null).loading, false)
    assert.equal(initialScreening(null).followups, true)
  })

  it('tags bank and plan questions', () => {
    assert.deepEqual(questionsFromSet({ type: 'behavioral', questions: [{ text: ' Tell me ' }, { text: '' }] }),
      [{ text: 'Tell me', tag: 'behavioral' }])
    const plan = { phases: [
      { kind: 'intro', questions: [{ text: 'Hi' }] },
      { kind: 'qa', section: 'technical', questions: [{ text: 'What is a B-tree?' }] },
      { kind: 'qa', section: 'behavioral', questions: [{ text: 'A conflict?' }] },
    ] }
    assert.deepEqual(planQuestions(plan), [
      { text: 'What is a B-tree?', tag: 'qa' },
      { text: 'A conflict?', tag: 'behavioral' },
    ])
    assert.deepEqual(planQuestions(null), [])
  })

  it('compares question lists after trimming, tags included', () => {
    const a = [{ text: ' Q1 ', tag: 'qa' }, { text: '', tag: 'qa' }]
    assert.ok(sameQuestions(a, [{ text: 'Q1', tag: 'qa' }]))
    assert.ok(!sameQuestions(a, [{ text: 'Q1', tag: 'behavioral' }]))
    assert.deepEqual(cleanQuestions([{ text: 'x', tag: 'weird' }]), [{ text: 'x', tag: 'qa' }])
  })

  it('moves a question up and down within bounds', () => {
    assert.deepEqual(moveItem(['a', 'b', 'c'], 2, -1), ['a', 'c', 'b'])
    const same = ['a', 'b']
    assert.equal(moveItem(same, 0, -1), same)
  })

  it('makes the question set body for the bank', () => {
    const body = questionSetBody(
      [{ text: 'Q1', tag: 'behavioral' }, { text: ' ', tag: 'qa' }],
      { candidateName: 'Jane Doe', position: 'Backend Engineer', language: 'vi' },
    )
    assert.deepEqual(body, {
      name: 'Screening · Backend Engineer', // never the candidate: the bank is shared
      type: 'behavioral',
      language: 'vi',
      questions: [{ text: 'Q1', must_ask: false, skippable: false, tag: 'behavioral' }],
    })
    assert.equal(questionSetBody([{ text: 'Q', tag: 'qa' }], { language: 'fr' }).language, 'en')
  })
})

describe('candidate and interviewers', () => {
  it('sends only the candidate fields HR changed', () => {
    const current = { candidate_name: 'Jane', candidate_email: 'j@x.io', candidate_phone: null }
    assert.deepEqual(candidateChanges({ name: 'Jane ', email: 'jane@x.io', phone: '' }, current),
      { email: 'jane@x.io' })
    assert.deepEqual(candidateChanges({ name: 'Jane', email: 'j@x.io', phone: '090' }, current),
      { phone: '090' })
  })

  it('parses typed interviewer emails', () => {
    assert.deepEqual(parseEmails('A@x.io, b@y.io;\na@x.io  nope'), {
      valid: ['a@x.io', 'b@y.io'],
      invalid: ['nope'],
    })
    assert.deepEqual(parseEmails(''), { valid: [], invalid: [] })
  })
})

describe('schedule field', () => {
  it('round-trips a time through the datetime-local value', () => {
    const iso = '2026-11-16T07:30:00.000Z'
    const local = toLocalInput(iso)
    assert.match(local, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/)
    assert.equal(localInputToIso(local), iso)
    assert.equal(toLocalInput(null), '')
    assert.equal(localInputToIso(''), null)
    assert.equal(localInputToIso('not a date'), null)
  })

  it('tells a future time', () => {
    assert.ok(isFuture('2026-11-16T07:30:00Z', Date.parse('2026-11-16T07:00:00Z')))
    assert.ok(!isFuture('2026-11-16T07:30:00Z', Date.parse('2026-11-16T08:00:00Z')))
    assert.ok(!isFuture(null))
  })
})

describe('reports and integrity', () => {
  it('formats the seek label as mm:ss', () => {
    assert.equal(formatSeek(83.7), '01:23')
    assert.equal(formatSeek(0), '00:00')
    assert.equal(formatSeek(-4), '00:00')
    assert.equal(formatSeek(null), '00:00')
    assert.equal(formatSeek(3725), '62:05')
  })

  it('labels integrity kinds, with a fallback', () => {
    assert.equal(integrityLabel('tab_switch'), 'Left the page')
    assert.equal(integrityLabel('gaze_away'), 'Looked away')
    assert.equal(integrityLabel('multiple_faces'), 'Another person in view')
    assert.equal(integrityLabel('phone_detected'), 'Phone in view')
    assert.equal(integrityLabel('secondary_monitor'), 'Second screen')
    assert.equal(integrityLabel('device_change'), 'Device change')
    assert.equal(integrityLabel('key_shortcut'), 'Shortcut')
    assert.equal(integrityLabel('screen_share_stopped'), 'Screen share stopped')
    assert.equal(integrityLabel(null), 'Other')
  })

  it('turns counts into chips, most frequent first', () => {
    assert.deepEqual(countChips({ gaze_away: 2, tab_switch: 5, phone_detected: 0 }), [
      { kind: 'tab_switch', label: 'Left the page', n: 5 },
      { kind: 'gaze_away', label: 'Looked away', n: 2 },
    ])
    assert.deepEqual(countChips(null), [])
  })

  it('formats durations, clock times and frame offsets', () => {
    assert.equal(formatDuration(4.24), '4.2 s')
    assert.equal(formatDuration(65), '1 min 05 s')
    assert.equal(formatDuration(null), '—')
    assert.match(formatClock(1763278325), /^\d{2}:\d{2}:\d{2}$/)
    assert.equal(formatClock(null), '')
    assert.equal(formatOffset(-3000), '−3 s')
    assert.equal(formatOffset(0), '0 s')
    assert.equal(formatOffset(2000), '+2 s')
  })

  it('finds the recording part of an event', () => {
    const parts = [{ id: 'r1', url: 'u1' }, { id: 'legacy', url: 'u2' }]
    assert.equal(recordingFor({ recording_id: 'legacy' }, parts).url, 'u2')
    assert.equal(recordingFor({ recording_id: null }, parts), null)
    assert.equal(recordingFor({ recording_id: 'zz' }, parts), null)
  })

  it('summarises an OA result', () => {
    assert.deepEqual(oaBreakdown({
      quiz: { correct: 7, total: 10 },
      coding: [{ task_id: 't1', title: 'Two Sum', passed: 5, total: 5 }, { task_id: 't2', passed: 1, total: 4 }],
      score: 80,
    }), ['Quiz 7/10', 'Two Sum 5/5 tests', 't2 1/4 tests'])
    assert.deepEqual(oaBreakdown({ quiz: { correct: 0, total: 0 }, coding: [] }), [])
    assert.deepEqual(oaBreakdown(null), [])
  })

  it('reads the roll-up from the generate response', () => {
    const rollup = { summary: 'S', recommendation: 'hire', risks: [], integrity_overview: 'ok' }
    assert.equal(rollupFrom(rollup), rollup)
    assert.equal(rollupFrom({ id: 'c1', rollup_report: rollup }), rollup)
    assert.equal(rollupFrom({ status: 'queued' }), null)
    assert.equal(rollupFrom(null), null)
  })

  it('renders free-form report fields as text', () => {
    assert.equal(asText('plain'), 'plain')
    assert.equal(asText(['a', null, 'b']), 'a; b')
    assert.equal(asText({ tab_switch: 3, note: 'x' }), 'Tab switch: 3 · Note: x')
    assert.equal(asText(null), '')
  })

  it('labels scores and verdicts', () => {
    assert.equal(scoreLabel({ score: 71.6, overall_score: 3.6 }), '72/100')
    assert.equal(scoreLabel({ overall_score: 3.64 }), '3.6/5')
    assert.equal(scoreLabel(null), null)
    assert.equal(verdict('borderline').label, 'Borderline')
    assert.equal(verdict('maybe'), null)
  })
})

describe('errors', () => {
  const err = (status, detail) => Object.assign(new Error(detail ?? 'x'), { status, detail })

  it('tells a route that is not on the backend yet from a real error', () => {
    assert.ok(isUnavailable(err(404, 'Not Found')))
    assert.ok(isUnavailable(err(501)))
    assert.ok(isUnavailable(err(405, 'Method Not Allowed')))
    assert.ok(!isUnavailable(err(404, 'Interview not found')))
    assert.ok(!isUnavailable(err(409, 'locked')))
    assert.equal(errorText(err(404, 'Not Found'), 'The overview'), 'The overview is not available yet.')
    assert.equal(errorText(err(409, 'locked'), 'Saving'), 'locked')
  })

  it('reads FastAPI details', () => {
    assert.equal(detailText('boom'), 'boom')
    assert.equal(detailText([{ msg: 'a' }, { msg: 'b' }]), 'a; b')
    assert.equal(detailText(null), null)
  })
})
