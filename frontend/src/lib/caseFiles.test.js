import test from 'node:test'
import assert from 'node:assert/strict'
import { afterSend, applyStaged, docView, fmtSize, uploadName } from './caseFiles.js'

test('fmtSize in KB below a megabyte, one decimal in MB, per language', () => {
  assert.equal(fmtSize(300, 'en'), '1 KB')
  assert.equal(fmtSize(820 * 1024, 'en'), '820 KB')
  assert.equal(fmtSize(1.4 * 1024 * 1024, 'en'), '1.4 MB')
  assert.equal(fmtSize(1.4 * 1024 * 1024, 'vi'), '1,4 MB')
})

const saved = { name: 'cv.pdf', size: 2048, uploaded_at: '2026-12-18T09:00:00+00:00', url: '/api/media/x' }
const file = { name: 'new.docx', size: 4096 }

test('docView: a staged file wins over the saved one', () => {
  assert.deepEqual(docView(saved, { file }, 'text'), { mode: 'staged', name: 'new.docx', size: 4096 })
})

test('docView: the saved file when nothing is staged', () => {
  assert.deepEqual(docView(saved, null, 'text'), { mode: 'saved', name: 'cv.pdf', size: 2048, uploaded_at: saved.uploaded_at, url: saved.url })
})

test('docView: a staged removal leaves typed text or nothing', () => {
  assert.deepEqual(docView(saved, 'remove', 'still here'), { mode: 'typed' })
  assert.deepEqual(docView(saved, 'remove', '  '), { mode: 'empty' })
})

test('docView: text with no file is typed, nothing is empty', () => {
  assert.deepEqual(docView(null, null, 'pasted JD'), { mode: 'typed' })
  assert.deepEqual(docView(null, null, ''), { mode: 'empty' })
})

test('applyStaged uploads files, removes on "remove", and reports the kinds that failed', async () => {
  const calls = []
  const api = {
    put: async (p, body) => { calls.push(['put', p, body.get('file')?.name]); if (p.endsWith('/cv')) throw new Error('down') },
    del: async (p) => { calls.push(['del', p]) },
  }
  const blob = new File(['x'], 'jd.pdf')
  const out = await applyStaged('c1', { jd: { file: blob }, cv: { file: new File(['y'], 'cv.pdf') } }, api)
  assert.deepEqual(out, { failed: ['cv'], refused: [] })
  assert.deepEqual(calls, [['put', '/cases/c1/files/jd', 'jd.pdf'], ['put', '/cases/c1/files/cv', 'cv.pdf']])

  calls.length = 0
  assert.deepEqual(await applyStaged('c1', { jd: 'remove', cv: null }, api), { failed: [], refused: [] })
  assert.deepEqual(calls, [['del', '/cases/c1/files/jd']])
})

test('uploadName adds the extension the backend checks when the name lacks it', () => {
  assert.equal(uploadName('CV Lan.PDF', 'pdf'), 'CV Lan.PDF')
  assert.equal(uploadName('cv', 'pdf'), 'cv.pdf')
  assert.equal(uploadName('notes.md', 'txt'), 'notes.md.txt')
})

test('applyStaged: a file the server refuses (413 / 415) is not retried', async () => {
  const refuse = Object.assign(new Error('file_type'), { status: 415, detail: 'file_type' })
  const api = { put: async (p) => { if (p.endsWith('/jd')) throw refuse; throw Object.assign(new Error('x'), { status: 503 }) }, del: async () => {} }
  const out = await applyStaged('c1', { jd: { file: new File(['a'], 'jd.txt') }, cv: { file: new File(['b'], 'cv.pdf') } }, api)
  assert.deepEqual(out.failed, ['cv'])
  assert.deepEqual(out.refused.map((r) => [r.kind, r.error.detail]), [['jd', 'file_type']])
})

test('afterSend keeps a kind HR picked again while the upload ran, and the kinds to retry', () => {
  const sent = { jd: { file: 'a' }, cv: { file: 'b' } }
  const newer = { file: 'c' }
  assert.deepEqual(afterSend({ jd: sent.jd, cv: newer }, sent, ['jd']), { jd: sent.jd, cv: newer })
  assert.deepEqual(afterSend({ ...sent }, sent, []), { jd: null, cv: null })
})
