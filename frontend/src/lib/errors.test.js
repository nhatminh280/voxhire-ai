// F3: every error code the backend raises (HTTPException(<status>, "<code>")) has an errors.<code> sentence in en and vi,
// so errText never falls back to the humanized code (English fragments in the Vietnamese UI).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { errText } from './api.js'
import { hasKey, humanize, translate } from './i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'

const DICTS = { en, vi }
const BACKEND = fileURLToPath(new URL('../../../backend/app', import.meta.url))
// Codes built at runtime: f"phase_{status}", f"cannot_invite_from_{state}", f"ai_{orchestrator status}"
const DYNAMIC = [
  ...['draft', 'invited', 'in_progress', 'evaluating', 'done', 'canceled', 'skipped'].map((s) => `phase_${s}`),
  ...['invited', 'in_progress', 'evaluating', 'done', 'skipped'].map((s) => `cannot_invite_from_${s}`),
  ...[400, 404, 409, 422, 429].map((s) => `ai_${s}`),
  // reschedule_allowed's refusals
  'not_invited', 'already_started', 'limit_reached', 'request_open',
]

function pyFiles(dir) {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    if (statSync(p).isDirectory()) return n === '__pycache__' ? [] : pyFiles(p)
    return n.endsWith('.py') ? [p] : []
  })
}

const backendCodes = () => {
  const codes = new Set()
  for (const f of pyFiles(BACKEND)) {
    for (const m of readFileSync(f, 'utf8').matchAll(/HTTPException\(\s*\d+\s*,\s*(?:detail\s*=\s*)?"([a-z0-9_]+)"/g)) codes.add(m[1])
  }
  return [...codes].sort()
}

test('every backend error code has errors.<code> in en and vi', { skip: !existsSync(BACKEND) && 'backend/ not checked out' }, () => {
  const codes = backendCodes()
  assert.ok(codes.length > 50, `only ${codes.length} codes found: the scan is broken`)
  const missing = []
  for (const lang of ['en', 'vi']) for (const c of [...codes, ...DYNAMIC]) if (!hasKey(DICTS, lang, `errors.${c}`)) missing.push(`${lang}:${c}`)
  assert.deepEqual(missing, [])
})

test('errText gives the sentence, not the humanized code', () => {
  for (const lang of ['en', 'vi']) {
    const t = (k, v) => translate(DICTS, lang, k, v)
    for (const c of ['invalid_credentials', 'too_many_attempts', 'wrong_password', 'password_too_short', 'consent_required',
      'window_not_open', 'time_over', 'not_started', 'phase_done', 'ai_409']) {
      const text = errText({ detail: c }, t)
      assert.notEqual(text, humanize(c), `${lang}:${c}`)
      assert.equal(text, DICTS[lang].errors[c])
    }
  }
})
