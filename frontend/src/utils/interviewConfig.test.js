// HR interview checklist (issue 4A): form state -> backend InterviewConfig.

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import { DEFAULT_CONFIG, PRESETS } from '../constants/interview.js'
import {
  cleanList,
  matchingPreset,
  summarizeConfig,
  toApiConfig,
  toggleFocus,
} from './interviewConfig.js'

describe('toApiConfig', () => {
  it('sends nothing for an untouched checklist', () => {
    assert.equal(toApiConfig(DEFAULT_CONFIG), null)
    assert.equal(toApiConfig(null), null)
  })

  it('sends only what HR changed, in the backend shape', () => {
    const api = toApiConfig({
      ...DEFAULT_CONFIG,
      includeWrapup: false,
      qaQuestions: '3',
      duration: '45',
      focusAreas: ['System design', ' system design ', ''],
      mustAsk: ['  Why us?  ', '', 'Notice period?'],
    })
    assert.deepEqual(api, {
      include_wrapup: false,
      qa_questions: 3,
      duration_minutes: 45,
      focus_areas: ['System design'],
      must_ask: ['Why us?', 'Notice period?'],
    })
  })

  it('caps the lists at the backend limits', () => {
    const api = toApiConfig({
      ...DEFAULT_CONFIG,
      focusAreas: ['a', 'b', 'c', 'd', 'e', 'f', 'g'],
      mustAsk: ['1', '2', '3', '4', '5', '6'],
    })
    assert.equal(api.focus_areas.length, 6)
    assert.equal(api.must_ask.length, 5)
  })
})

describe('checklist helpers', () => {
  it('cleanList trims, drops blanks and case-insensitive repeats', () => {
    assert.deepEqual(cleanList([' A ', 'a', '', null, 'B']), ['A', 'B'])
  })

  it('matchingPreset finds the preset, null once customised', () => {
    assert.equal(matchingPreset(DEFAULT_CONFIG, PRESETS).id, 'standard')
    const quick = PRESETS.find((p) => p.id === 'quick')
    assert.equal(matchingPreset({ ...quick.config }, PRESETS).id, 'quick')
    assert.equal(
      matchingPreset({ ...quick.config, duration: '60' }, PRESETS),
      null,
    )
  })

  it('toggleFocus adds, removes case-insensitively, and caps at 6', () => {
    const one = toggleFocus(DEFAULT_CONFIG, 'Teamwork')
    assert.deepEqual(one.focusAreas, ['Teamwork'])
    assert.deepEqual(toggleFocus(one, 'teamwork').focusAreas, [])
    const full = { ...DEFAULT_CONFIG, focusAreas: ['a', 'b', 'c', 'd', 'e', 'f'] }
    assert.equal(toggleFocus(full, 'g'), full)
  })

  it('summarizeConfig renders the stored config for plan review', () => {
    assert.deepEqual(summarizeConfig(null), [])
    assert.deepEqual(
      summarizeConfig({
        include_intro: false,
        include_wrapup: false,
        qa_questions: 3,
        duration_minutes: 30,
        focus_areas: ['Teamwork'],
        must_ask: ['Why us?'],
      }),
      [
        { label: 'Skipped sections', value: 'opening, wrap-up' },
        { label: 'Core Q&A', value: '3 questions' },
        { label: 'Duration', value: '30 min' },
        { label: 'Focus areas', value: 'Teamwork' },
        { label: 'Must-ask', value: '1 question' },
      ],
    )
  })
})
