// Monaco bundled with the app — no CDN (SOW-03 §4, T19).
import { loader } from '@monaco-editor/react'
// Core editor + only the languages we offer (highlighting via Monarch; no TS language service):
// keeps the bundle and the build memory small.
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api'
import 'monaco-editor/esm/vs/editor/editor.all'
import 'monaco-editor/esm/vs/basic-languages/python/python.contribution'
import 'monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution'
import 'monaco-editor/esm/vs/basic-languages/typescript/typescript.contribution'
import 'monaco-editor/esm/vs/basic-languages/java/java.contribution'
import 'monaco-editor/esm/vs/basic-languages/cpp/cpp.contribution'
import 'monaco-editor/esm/vs/basic-languages/csharp/csharp.contribution'
import 'monaco-editor/esm/vs/basic-languages/go/go.contribution'
import 'monaco-editor/esm/vs/basic-languages/rust/rust.contribution'
import 'monaco-editor/esm/vs/basic-languages/kotlin/kotlin.contribution'
import 'monaco-editor/esm/vs/basic-languages/sql/sql.contribution'
import 'monaco-editor/esm/vs/basic-languages/markdown/markdown.contribution'
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'

self.MonacoEnvironment = { getWorker: () => new EditorWorker() }

monaco.editor.defineTheme('vx-dark', {
  base: 'vs-dark', inherit: true,
  rules: [{ token: 'comment', foreground: '6B7280' }, { token: 'keyword', foreground: '4edea3' }, { token: 'string', foreground: 'bacbbe' }, { token: 'number', foreground: '80ff9a' }],
  colors: {
    'editor.background': '#0A0F0D', 'editor.lineHighlightBackground': '#111815', 'editorLineNumber.foreground': '#3b4a41',
    'editorLineNumber.activeForeground': '#00E599', 'editorCursor.foreground': '#00E599', 'editor.selectionBackground': '#00e59933',
    'editorIndentGuide.background1': '#1F3D2F',
  },
})
loader.config({ monaco })
export { monaco }
export const MONACO_LANG = { python: 'python', javascript: 'javascript', java: 'java', cpp: 'cpp', plaintext: 'plaintext' }
export const NOTEPAD_LANGS = ['plaintext', 'python', 'javascript', 'typescript', 'java', 'cpp', 'csharp', 'go', 'rust', 'kotlin', 'sql', 'markdown']
