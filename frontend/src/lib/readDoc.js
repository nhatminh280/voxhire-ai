// Read the text of a JD / CV file in the browser (#45, option A): PDF with pdf.js, DOCX with mammoth, TXT as is. The file
// never leaves the browser and is not stored: only the text goes into the form, for HR to review, edit and save. Both
// libraries are loaded on first use, so they are not in the main bundle.
import { cleanDocText, DOC_MAX_BYTES, docKind, looksScanned } from './docText.js'

const fail = (code) => Object.assign(new Error(code), { code })

async function pdfText(buf) {
  const pdfjs = await import('pdfjs-dist')
  // bundled as a .js worker, as Monaco's (lib/monaco.js): no .mjs file for nginx to serve with the wrong type
  const { default: PdfWorker } = await import('pdfjs-dist/build/pdf.worker.min.mjs?worker')
  const port = new PdfWorker()
  const worker = new pdfjs.PDFWorker({ port })
  const stop = () => { worker.destroy(); port.terminate() }
  const task = pdfjs.getDocument({ data: new Uint8Array(buf), isEvalSupported: false, worker })
  let doc
  try {
    doc = await task.promise
  } catch (e) {
    await task.destroy()
    stop()
    throw fail(e?.name === 'PasswordException' ? 'encrypted' : 'unreadable')
  }
  const pages = []
  try {
    for (let n = 1; n <= doc.numPages; n++) {
      const page = await doc.getPage(n)
      const { items } = await page.getTextContent()
      pages.push(items.map((it) => (it.str || '') + (it.hasEOL ? '\n' : '')).join(''))
      page.cleanup()
    }
  } finally {
    await task.destroy()
    stop()
  }
  const text = pages.join('\n\n')
  if (looksScanned(text, pages.length)) throw fail('scanned')
  return text
}

async function docxText(buf) {
  const { default: mammoth } = await import('mammoth')
  try {
    return (await mammoth.extractRawText({ arrayBuffer: buf })).value
  } catch {
    throw fail('unreadable')
  }
}

// → { text, cut, kind }; throws an Error whose `code` docErrorText turns into a message for HR.
export async function readDocText(file) {
  const kind = docKind(file)
  if (kind === 'doc') throw fail('old_word')
  if (!kind) throw fail('unsupported')
  if (file.size > DOC_MAX_BYTES) throw fail('too_large')
  const raw = kind === 'txt' ? await file.text() : kind === 'pdf' ? await pdfText(await file.arrayBuffer()) : await docxText(await file.arrayBuffer())
  const { text, cut } = cleanDocText(raw)
  if (!text) throw fail('empty')
  return { text, cut, kind }
}
