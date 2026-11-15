import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { cleanName, joinState, loadProblem, nameError, phaseLabel, roleHint } from './interviewerJoin.js'

describe('interviewerJoin', () => {
  it('cleans and checks the name like the backend (1-60 characters)', () => {
    assert.equal(cleanName('  Dana   Le '), 'Dana Le')
    assert.equal(nameError('Dana'), null)
    assert.equal(nameError('   '), 'Enter your name to join.')
    assert.equal(nameError('', { required: false }), null)  // the HR owner: the login is used
    assert.equal(nameError('x'.repeat(60)), null)
    assert.match(nameError('x'.repeat(61)), /at most 60/)
  })

  it('names the round and the interviewer’s part in it', () => {
    assert.equal(phaseLabel('screening', 'ai_led'), 'Screening (AI interviewer)')
    assert.equal(phaseLabel('technical', 'human_led'), 'Technical interview')
    assert.equal(phaseLabel('made_up', 'x'), 'Interview')
    assert.match(roleHint('human_led'), /camera and microphone/)
    assert.match(roleHint('ai_led'), /without being seen/)
  })

  it('lets the interviewer in only while the session is scheduled or running', () => {
    assert.equal(joinState('scheduled'), 'open')
    assert.equal(joinState('in_progress'), 'open')
    assert.equal(joinState('draft'), 'not_scheduled')
    assert.equal(joinState('created'), 'not_scheduled')
    assert.equal(joinState('canceled'), 'canceled')
    for (const s of ['evaluating', 'completed', 'failed']) assert.equal(joinState(s), 'ended')
  })

  it('tells a bad link from a passing error', () => {
    assert.equal(loadProblem(401), 'invalid')
    assert.equal(loadProblem(403), 'invalid')
    assert.equal(loadProblem(404), 'missing')
    assert.equal(loadProblem(502), 'error')
    assert.equal(loadProblem(undefined), 'error')
  })
})
