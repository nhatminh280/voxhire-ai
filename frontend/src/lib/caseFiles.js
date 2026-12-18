// The JD / CV files of a case (backend case_files.py): what a card shows and what Save sends. A picked file is
// "staged" ({ file }) until the case is saved; 'remove' stages a removal. The text read from the file goes in
// jd_text / cv_text as before: the AI reads that, the file is kept for HR to open again.

export const KINDS = ['jd', 'cv']

const num = (n, lang, digits) => n.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-GB', { maximumFractionDigits: digits })

export function fmtSize(bytes, lang) {
  if (bytes < 1024 * 1024) return `${num(Math.max(1, Math.round(bytes / 1024)), lang, 0)} KB`
  return `${num(Math.round(bytes / 1024 / 1024 * 10) / 10, lang, 1)} MB`
}

// mode: empty (nothing yet) | staged (a picked file, not saved) | saved (the kept file) | typed (text, no file)
export function docView(saved, staged, text) {
  if (staged && staged !== 'remove') return { mode: 'staged', name: staged.file.name, size: staged.file.size }
  if (saved && staged !== 'remove') return { mode: 'saved', name: saved.name, size: saved.size, uploaded_at: saved.uploaded_at, url: saved.url }
  return (text || '').trim() ? { mode: 'typed' } : { mode: 'empty' }
}

const REFUSED = [413, 415] // the server will never take this file: retrying cannot help

// Uploads / removals after the case itself is saved; a failure does not stop the other kind.
// → { failed: [kind] (worth another Save), refused: [{ kind, error }] (file too large / not a real PDF, DOCX, TXT) }
export async function applyStaged(cid, staged, api) {
  const failed = [], refused = []
  for (const k of KINDS) {
    const s = staged[k]
    if (!s) continue
    try {
      if (s === 'remove') await api.del(`/cases/${cid}/files/${k}`)
      else {
        const body = new FormData()
        body.append('file', s.file, s.file.name)
        await api.put(`/cases/${cid}/files/${k}`, body)
      }
    } catch (error) {
      if (REFUSED.includes(error?.status)) refused.push({ kind: k, error })
      else failed.push(k)
    }
  }
  return { failed, refused }
}

// The staged state once a Save's uploads are done: a kind sent and not to retry is cleared, unless HR picked another
// file for it while the upload ran (then that newer pick stays).
export const afterSend = (current, sent, failed) =>
  Object.fromEntries(KINDS.map((k) => [k, current[k] !== sent[k] || failed.includes(k) ? current[k] : null]))

// The backend keeps a file by its extension: a file picked by its type only ("cv", a PDF) gets one.
export const uploadName = (name, kind) => (name.toLowerCase().endsWith(`.${kind}`) ? name : `${name}.${kind}`)
