import { test } from 'node:test'
import assert from 'node:assert/strict'
import { canResend } from './mail.js'

const NOW = Date.parse('2026-12-08T10:00:00+00:00')

test('failed statuses can always be resent', () => {
  assert.equal(canResend({ mail_status: 'failed: smtp', decided_at: '2026-12-08T10:00:00+00:00' }, NOW), true)
})

test('a fresh sending mail is still in its SMTP window', () => {
  assert.equal(canResend({ mail_status: 'sending', decided_at: '2026-12-08T09:59:00+00:00' }, NOW), false)
})

test('a sending mail older than 2 minutes is stale and can be resent', () => {
  assert.equal(canResend({ mail_status: 'sending', decided_at: '2026-12-08T09:57:00+00:00' }, NOW), true)
})

test('a sent mail, a missing row or a bad date is never resendable', () => {
  assert.equal(canResend({ mail_status: 'sent', decided_at: '2026-12-08T09:00:00+00:00' }, NOW), false)
  assert.equal(canResend(undefined, NOW), false)
  assert.equal(canResend({ mail_status: 'sending', decided_at: 'garbage' }, NOW), false)
})
