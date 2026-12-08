import test from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { flatKeys, hasKey } from './i18n.js'
import en from '../i18n/en.js'
import vi from '../i18n/vi.js'

const SRC = fileURLToPath(new URL('..', import.meta.url))
const DICTS = { en, vi }

test('en and vi dictionaries have identical keys', () => {
  const a = new Set(flatKeys(en)), b = new Set(flatKeys(vi))
  const missingVi = [...a].filter((k) => !b.has(k))
  const missingEn = [...b].filter((k) => !a.has(k))
  assert.deepEqual(missingVi, [], `keys missing in vi: ${missingVi}`)
  assert.deepEqual(missingEn, [], `keys missing in en: ${missingEn}`)
})

function walk(dir) {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    if (statSync(p).isDirectory()) return n === 'i18n' ? [] : walk(p)
    return /\.jsx?$/.test(n) && !/\.test\.js$/.test(n) ? [p] : []
  })
}

test('every static t("a.b") key used in source exists in en and vi', () => {
  // t('a.b') and tFor(lang, 'a.b'): a template-literal key (dynamic) is not checked here
  const re = /(?<![\w.$])t\(\s*(['"])([\w.]+)\1|(?<![\w.$])tFor\(\s*[\w.]+\s*,\s*(['"])([\w.]+)\3/g
  const bad = []
  for (const f of walk(SRC)) {
    const text = readFileSync(f, 'utf8')
    for (const m of text.matchAll(re)) {
      const key = m[2] || m[4]
      for (const lang of ['en', 'vi']) if (!hasKey(DICTS, lang, key)) bad.push(`${f.slice(SRC.length)}: ${key} (${lang})`)
    }
  }
  assert.deepEqual(bad, [])
})
