// Shared Monaco notepad (SOW-06 §4): Yjs Y.Text bound with y-monaco, carried over the LiveKit
// data channel (topic `notepad`). One Y.Doc per station; the interviewer who opened it seeds it.
import '../lib/monaco.js'
import { useEffect, useRef, useState } from 'react'
import Editor from '@monaco-editor/react'
import { MonacoBinding } from 'y-monaco'
import { client } from '../lib/api.js'
import { NOTEPAD_LANGS } from '../lib/monaco.js'
import { seedDoc, useYSync } from '../lib/ysync.js'
import { useT } from '../i18n/I18nProvider.jsx'
import { useData } from './CallStage.jsx'

const LANG_LABEL = { cpp: 'C++', csharp: 'C#', javascript: 'JavaScript', typescript: 'TypeScript', sql: 'SQL', json: 'JSON' }
const langLabel = (l) => LANG_LABEL[l] || l[0].toUpperCase() + l.slice(1)
const te = new TextEncoder()

/** Monaco bound to `doc.getText(textName)` + a language picker synced on `langTopic`. */
export function SharedEditor({ room, doc, version, textName, synced, lang, setLang, langTopic, langKey, canEdit, caps, height = 420, children }) {
  const { t } = useT()
  const langName = (l) => (l === 'plaintext' ? t('interviewer.notepad.plaintext') : langLabel(l))
  useData(room, langTopic, (m) => { if (m.key === langKey && NOTEPAD_LANGS.includes(m.language)) setLang(m.language) })
  const pick = (l) => {
    setLang(l)
    room?.localParticipant.publishData(te.encode(JSON.stringify({ key: langKey, language: l })), { reliable: true, topic: langTopic }).catch(() => {})
  }
  return (
    <div className="editor-shell" data-proctor-allow>
      <div className="editor-bar">
        <span className="caps">{caps}</span>
        {!synced && <span className="row gap-8 small muted"><span className="spinner" />{t('candidate.workspace.syncing')}</span>}
        <span className="spacer" />
        {children}
        {canEdit ? (
          <select className="select np-lang" value={lang} onChange={(e) => pick(e.target.value)} aria-label={t('candidate.workspace.editorLang')}>
            {NOTEPAD_LANGS.map((l) => <option key={l} value={l}>{langName(l)}</option>)}
          </select>
        ) : <span className="pill dim">{langName(lang)}</span>}
      </div>
      {doc ? (
        <Editor
          key={version}
          height={height}
          theme="vx-dark"
          language={lang}
          path={`${textName}-${langKey}-${version}`}
          options={{ readOnly: !canEdit, minimap: { enabled: false }, fontSize: 13, fontFamily: 'JetBrains Mono, monospace', scrollBeyondLastLine: false, automaticLayout: true, tabSize: 4 }}
          onMount={(editor) => {
            // y-monaco destroys the binding itself when the model is disposed (on unmount)
            new MonacoBinding(doc.getText(textName), editor.getModel(), new Set([editor])) // eslint-disable-line no-new
          }}
        />
      ) : <div className="skeleton" style={{ height }} />}
    </div>
  )
}

/** Periodic save (every 5 s when changed + on unmount). */
export function useAutosave(enabled, getSnap, save, deps) {
  const ref = useRef({ getSnap, save })
  ref.current = { getSnap, save }
  useEffect(() => {
    if (!enabled) return
    // Bound to this render's doc / station, so the final save on cleanup goes to the right place.
    const { getSnap: snapFn, save: saveFn } = ref.current
    let last = null
    const tick = () => {
      let snap = null
      try { snap = snapFn() } catch { return }
      if (!snap) return
      const k = JSON.stringify(snap)
      if (k === last) return
      last = k
      saveFn(snap)
    }
    const id = setInterval(tick, 5000)
    return () => { clearInterval(id); tick() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, ...deps])
}

/**
 * props: room, sid, token, segment ({id, notepad_text, notepad_language}), seed (this client opened the station),
 * canEdit (false for hidden observers), canSave (interviewers), apiRef (→ {snapshot()}), height
 */
export default function Notepad({ room, sid, token, segment, seed, canEdit = true, canSave = false, apiRef, height = 420 }) {
  const { t } = useT()
  const segId = segment?.id
  const [lang, setLang] = useState(segment?.notepad_language || 'plaintext')
  const langRef = useRef(lang)
  langRef.current = lang
  useEffect(() => { setLang(segment?.notepad_language || 'plaintext') }, [segId]) // eslint-disable-line react-hooks/exhaustive-deps

  const { doc, version, synced, hasState } = useYSync({
    room, topic: 'notepad', docKey: segId,
    seed: seed ? (d) => seedDoc(d, (yd) => yd.getText('notepad').insert(0, segment.notepad_text || '')) : null,
    fallback: async (d) => {
      if (!canSave) return
      let text = segment.notepad_text || ''
      try {
        const r = await client(token).get(`/room/${sid}/segments`)
        text = (r.segments || []).find((g) => g.id === segId)?.notepad_text ?? text
      } catch { /* keep */ }
      if (!d.getText('notepad').length && text) seedDoc(d, (yd) => yd.getText('notepad').insert(0, text))
    },
  })

  const snapshot = () => ({ text: doc ? doc.getText('notepad').toString() : (segment?.notepad_text || ''), language: langRef.current })
  if (apiRef) apiRef.current = { snapshot, segmentId: segId }
  useAutosave(canSave && !!doc, () => (hasState() ? snapshot() : null),
    (snap) => client(token).put(`/room/${sid}/segments/${segId}/notepad`, snap).catch(() => {}), [doc, segId, sid, token])

  if (!segment) return null
  return (
    <SharedEditor room={room} doc={doc} version={version} textName="notepad" synced={synced} lang={lang} setLang={setLang}
      langTopic="notepad-lang" langKey={segId} canEdit={canEdit} caps={t('interviewer.notepad.caps')} height={height} />
  )
}
