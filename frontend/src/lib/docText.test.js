import { test } from 'node:test'
import assert from 'node:assert/strict'
import { translate } from './i18n.js'
import en from '../i18n/en.js'
import { cleanDocText, DOC_MAX_CHARS, docErrorText, docKind, looksScanned } from './docText.js'

test('kind: by extension first, then by MIME type; old Word is told apart', () => {
  assert.equal(docKind({ name: 'CV Nguyen Van A.PDF' }), 'pdf')
  assert.equal(docKind({ name: 'jd.docx' }), 'docx')
  assert.equal(docKind({ name: 'notes.txt' }), 'txt')
  assert.equal(docKind({ name: 'old.doc' }), 'doc')
  assert.equal(docKind({ name: 'scan', type: 'application/pdf' }), 'pdf')
  assert.equal(docKind({ name: 'cv', type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }), 'docx')
  assert.equal(docKind({ name: 'photo.png', type: 'image/png' }), null)
  assert.equal(docKind(undefined), null)
})

test('clean: line ends, blanks, page-number lines and outer space', () => {
  const raw = '  Nguyễn Văn A\r\nBackend Engineer   \n\n\n\nExperience\n1\nPage 2 of 3\n- 3 -\nTrang 4/5\n\u00a0Go, Python\f\n\n'
  assert.deepEqual(cleanDocText(raw), { text: 'Nguyễn Văn A\nBackend Engineer\n\nExperience\nGo, Python', cut: false })
})

test('clean: a number inside a line, or a year, stays', () => {
  assert.equal(cleanDocText('Since 2019\n2019\n5 years of Go').text, 'Since 2019\n2019\n5 years of Go')
})

test('clean: cut to what the AI routes read, and said so', () => {
  const { text, cut } = cleanDocText('x'.repeat(DOC_MAX_CHARS + 10))
  assert.equal(text.length, DOC_MAX_CHARS)
  assert.equal(cut, true)
  assert.deepEqual(cleanDocText(''), { text: '', cut: false })
})

test('scanned: almost no text for its pages', () => {
  assert.equal(looksScanned('', 1), true)
  assert.equal(looksScanned(' \n\n 1 \n', 3), true)
  assert.equal(looksScanned('Nguyen Van A, Backend Engineer, 5 years of Go', 1), false)
  assert.equal(looksScanned('Nguyen Van A, Backend Engineer', 5), true) // 5 pages, one line: the rest are images
})

const t = (k, v) => translate({ en }, 'en', k, v)

test('error text: every code says what HR can do', () => {
  for (const code of ['too_large', 'unsupported', 'old_word', 'scanned', 'empty', 'encrypted', 'unreadable']) {
    assert.match(docErrorText(code, t), /\./)
  }
  assert.match(docErrorText('old_word', t), /\.docx/)
  assert.match(docErrorText('scanned', t), /Paste/)
})
