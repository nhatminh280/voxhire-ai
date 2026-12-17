import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hasKey } from '../../lib/i18n.js'
import en from '../../i18n/en.js'
import vi from '../../i18n/vi.js'
import { NEED_CODES } from '../metrics.js'
import { PHASES } from '../../lib/phase.js'

const DICTS = { en, vi }
const missing = (prefix, codes) => ['en', 'vi'].flatMap((l) => codes.filter((c) => !hasKey(DICTS, l, `${prefix}.${c}`)).map((c) => `${l}:${prefix}.${c}`))

test('every need code has dash.needs.<code>', () => assert.deepEqual(missing('dash.needs', NEED_CODES), []))
test('every period has dash.period.<p>', () => assert.deepEqual(missing('dash.period', ['7', '30', '90', 'all']), []))
test('every round type has phase.<type>', () => assert.deepEqual(missing('phase', PHASES), []))
