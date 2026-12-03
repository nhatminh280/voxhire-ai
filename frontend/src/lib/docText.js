// Text taken out of a JD / CV file (#45): which files can be read, and how the extracted text is tidied before it goes
// into the case form, where HR reviews and edits it. Pure helpers: the reading itself is in readDoc.js.

export const DOC_MAX_BYTES = 10 * 1024 * 1024 // a CV or JD file larger than this is refused
// What the AI routes read of jd_text / cv_text (backend SUGGEST_LIMITS): text past it would never be used.
export const DOC_MAX_CHARS = 100_000
export const DOC_ACCEPT = '.pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain'

// 'pdf' | 'docx' | 'txt' | 'doc' (old Word, not readable here) | null, by extension first, then by MIME type.
export function docKind(file) {
  const name = String(file?.name || '').toLowerCase()
  const ext = name.includes('.') ? name.slice(name.lastIndexOf('.') + 1) : ''
  if (['pdf', 'docx', 'txt', 'doc'].includes(ext)) return ext
  const type = String(file?.type || '')
  if (type === 'application/pdf') return 'pdf'
  if (type === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') return 'docx'
  if (type === 'application/msword') return 'doc'
  if (type.startsWith('text/plain')) return 'txt'
  return null
}

// A line that is only a page number ("3", "- 3 -", "Page 3", "Page 3 of 5", "Trang 3/5"): dropped.
const PAGE_LINE = /^\s*(?:[-–—]\s*)?(?:(?:page|trang)\s*)?\d{1,3}(?:\s*(?:\/|of|trên)\s*\d{1,3})?(?:\s*[-–—])?\s*$/i

// Tidy extracted text: one kind of line end, lines trimmed, no page-number lines, at most one empty line in a row,
// trimmed, cut to DOC_MAX_CHARS. → { text, cut } (cut: the file had more text than is kept).
export function cleanDocText(raw) {
  const lines = String(raw || '')
    .replace(/\r\n?/g, '\n')
    .replace(/\u00a0/g, ' ')
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '')
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => !PAGE_LINE.test(l))
  const out = []
  for (const l of lines) {
    if (l.trim() === '' && (out.length === 0 || out[out.length - 1].trim() === '')) continue
    out.push(l)
  }
  const text = out.join('\n').trim()
  return text.length > DOC_MAX_CHARS ? { text: text.slice(0, DOC_MAX_CHARS), cut: true } : { text, cut: false }
}

// A PDF whose pages give (almost) no text is a scan without a text layer: HR has to paste the text by hand.
export const looksScanned = (text, pages) => String(text || '').replace(/\s/g, '').length < Math.max(20, 10 * (pages || 1))

// The message HR sees when a file cannot be read (the error codes readDoc.js throws).
export function docErrorText(code) {
  return {
    too_large: `The file is larger than ${DOC_MAX_BYTES / 1024 / 1024} MB.`,
    unsupported: 'Only PDF, DOCX and TXT files can be read. Save the file as PDF or DOCX, or paste the text.',
    old_word: 'Old Word files (.doc) cannot be read. Save it as .docx or PDF, or paste the text.',
    scanned: 'This PDF has no text layer (a scanned image). Paste the text by hand.',
    empty: 'No text was found in this file. Paste the text by hand.',
    encrypted: 'This PDF is password-protected. Remove the password or paste the text.',
  }[code] || 'The file could not be read. Paste the text by hand.'
}
