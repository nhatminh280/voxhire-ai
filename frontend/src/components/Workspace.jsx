// Free workspace (Phase 2 human / Phase 3 calls): a shared Editor or Whiteboard anyone in the call can open,
// independent of stations. Its own Y.Doc on data topic `scratch` (Y.Text 'scratch' + Y.Array 'strokes'),
// open / tool synced on topic `ui` {type:'workspace'}, snapshots saved to PUT /room/:sid/scratch.
import { useCallback, useEffect, useRef, useState } from 'react'
import { RoomEvent } from 'livekit-client'
import { client } from '../lib/api.js'
import { seedDoc, useYSync } from '../lib/ysync.js'
import { SharedEditor, useAutosave } from './Notepad.jsx'
import { useData } from './CallStage.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { Segmented } from './ui.jsx'

const enc = new TextEncoder()

/** Open / tool state shared by everyone in the room. */
export function useWorkspaceState(room) {
  const [ws, setWs] = useState({ open: false, tool: 'editor' })
  const ref = useRef(ws)
  ref.current = ws
  const send = useCallback((obj, to) => {
    if (room?.state === 'connected') room.localParticipant.publishData(enc.encode(JSON.stringify(obj)), { reliable: true, topic: 'ui', destinationIdentities: to }).catch(() => {})
  }, [room])
  useData(room, 'ui', (m) => { if (m.type === 'workspace') setWs({ open: !!m.open, tool: m.tool === 'whiteboard' ? 'whiteboard' : 'editor' }) })
  useEffect(() => {
    if (!room) return
    const onJoin = (p) => { if (ref.current.open) send({ type: 'workspace', ...ref.current }, [p.identity]) }
    room.on(RoomEvent.ParticipantConnected, onJoin)
    return () => room.off(RoomEvent.ParticipantConnected, onJoin)
  }, [room, send])
  const set = useCallback((open, tool = ref.current.tool) => { setWs({ open, tool }); send({ type: 'workspace', open, tool }) }, [send])
  return [ws, set]
}

/** The scratch doc lives for the whole call (closing the panel keeps the content). */
export function useScratch({ room, sid, token, canSave }) {
  const [lang, setLang] = useState('plaintext')
  const langRef = useRef(lang)
  langRef.current = lang
  const y = useYSync({
    room, topic: 'scratch', docKey: room ? 'scratch' : null,
    fallback: async (d) => {
      try {
        const r = await client(token).get(`/room/${sid}/scratch`)
        let strokes = []
        try { strokes = JSON.parse(r?.whiteboard?.text || '[]') } catch { /* bad snapshot */ }
        if (r?.editor?.language) setLang(r.editor.language)
        if (d.getText('scratch').length || d.getArray('strokes').length) return
        if (r?.editor?.text || strokes.length) {
          seedDoc(d, (t) => {
            if (r?.editor?.text) t.getText('scratch').insert(0, r.editor.text)
            if (strokes.length) t.getArray('strokes').push(strokes)
          })
        }
      } catch { /* nothing saved yet, or a phase without a workspace */ }
    },
  })
  const api = client(token)
  useAutosave(canSave && !!y.doc, () => (y.doc && y.hasState() ? { text: y.doc.getText('scratch').toString(), language: langRef.current } : null),
    (snap) => api.put(`/room/${sid}/scratch`, { tool: 'editor', ...snap }).catch(() => {}), [y.doc, sid, token])
  useAutosave(canSave && !!y.doc, () => (y.doc && y.hasState() ? { text: JSON.stringify(y.doc.getArray('strokes').toArray()), language: 'plaintext' } : null),
    (snap) => api.put(`/room/${sid}/scratch`, { tool: 'whiteboard', ...snap }).catch(() => {}), [y.doc, sid, token])
  return { ...y, lang, setLang }
}

export function WorkspaceButton({ ws, setWs }) {
  const { t } = useT()
  return ws.open
    ? <button className="btn sm ghost" onClick={() => setWs(false)} title={t('candidate.workspace.closeTitle')}>{t('candidate.workspace.close')}</button>
    : <button className="btn sm" onClick={() => setWs(true)} title={t('candidate.workspace.openTitle')}>{t('candidate.workspace.open')}</button>
}

const COLORS = ['#00E599', '#F9FAFB', '#F59E0B', '#ff6b6b']

function Whiteboard({ doc, canEdit, height }) {
  const { t } = useT()
  const wrap = useRef(null)
  const cv = useRef(null)
  const cur = useRef(null)
  const [color, setColor] = useState(COLORS[0])
  const [erase, setErase] = useState(false)
  const arr = doc?.getArray('strokes')

  const draw = useCallback(() => {
    const c = cv.current
    if (!c) return
    const ctx = c.getContext('2d')
    const W = c.width, H = c.height
    ctx.clearRect(0, 0, W, H)
    const all = [...(arr ? arr.toArray() : []), ...(cur.current ? [cur.current] : [])]
    for (const s of all) {
      const p = s.p
      if (!p || p.length < 2) continue
      ctx.globalCompositeOperation = s.e ? 'destination-out' : 'source-over'
      ctx.strokeStyle = s.c
      ctx.lineWidth = (s.e ? 18 : 2.5) * (W / 1000)
      ctx.lineCap = ctx.lineJoin = 'round'
      ctx.beginPath()
      ctx.moveTo(p[0] * W, p[1] * H)
      for (let i = 2; i < p.length; i += 2) ctx.lineTo(p[i] * W, p[i + 1] * H)
      if (p.length === 2) ctx.lineTo(p[0] * W + 0.1, p[1] * H)
      ctx.stroke()
    }
    ctx.globalCompositeOperation = 'source-over'
  }, [arr])

  useEffect(() => {
    if (!arr) return
    arr.observe(draw)
    draw()
    return () => arr.unobserve(draw)
  }, [arr, draw])
  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(() => {
      if (!cv.current) return
      const r = el.getBoundingClientRect()
      const dpr = window.devicePixelRatio || 1
      cv.current.width = Math.round(r.width * dpr)
      cv.current.height = Math.round(r.height * dpr)
      draw()
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [draw])

  const pt = (e) => {
    const r = cv.current.getBoundingClientRect()
    return [Math.round(((e.clientX - r.left) / r.width) * 1e4) / 1e4, Math.round(((e.clientY - r.top) / r.height) * 1e4) / 1e4]
  }
  const down = (e) => { if (!canEdit || !arr) return; cv.current.setPointerCapture(e.pointerId); cur.current = { c: color, e: erase, p: pt(e) }; draw() }
  const move = (e) => { if (!cur.current) return; cur.current.p.push(...pt(e)); draw() }
  const up = () => { if (!cur.current) return; const s = cur.current; cur.current = null; arr.push([s]) }

  return (
    <div className="editor-shell" data-proctor-allow>
      <div className="editor-bar">
        <span className="caps">{t('candidate.workspace.whiteboardShared')}</span>
        <span className="spacer" />
        {canEdit && <>
          <div className="row gap-4" role="radiogroup" aria-label={t('candidate.workspace.penColour')}>
            {COLORS.map((c) => (
              <button key={c} type="button" role="radio" aria-checked={!erase && color === c} aria-label={t('candidate.workspace.pen', { c })}
                className={`swatch ${!erase && color === c ? 'on' : ''}`} style={{ background: c }} onClick={() => { setColor(c); setErase(false) }} />
            ))}
          </div>
          <button type="button" className={`btn sm ${erase ? 'warn' : 'ghost'}`} aria-pressed={erase} onClick={() => setErase(!erase)}>{t('candidate.workspace.eraser')}</button>
          <button type="button" className="btn sm ghost" onClick={() => arr?.length && arr.delete(0, arr.length)}>{t('candidate.workspace.clear')}</button>
        </>}
      </div>
      <div ref={wrap} className="wb" style={{ height }}>
        <canvas ref={cv} onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
          style={{ cursor: canEdit ? (erase ? 'cell' : 'crosshair') : 'default' }} aria-label={t('candidate.workspace.whiteboardAria')} />
      </div>
    </div>
  )
}

/** The workspace panel. `scratch` = useScratch(...). */
export function Workspace({ room, scratch, ws, setWs, canEdit, height = 420 }) {
  const { t } = useT()
  return (
    <div className="col gap-8">
      <div className="row">
        <span className="caps">{t('candidate.workspace.title')}</span>
        {canEdit
          ? <Segmented value={ws.tool} options={[['editor', t('candidate.workspace.editor')], ['whiteboard', t('candidate.workspace.whiteboard')]]} onChange={(tool) => setWs(true, tool)} />
          : <span className="pill dim">{ws.tool}</span>}
        <span className="spacer" />
        {canEdit && <button className="btn sm ghost" onClick={() => setWs(false)}>{t('candidate.workspace.closeShort')}</button>}
      </div>
      {ws.tool === 'whiteboard'
        ? <Whiteboard doc={scratch.doc} canEdit={canEdit} height={height} />
        : <SharedEditor room={room} doc={scratch.doc} version={scratch.version} textName="scratch" synced={scratch.synced}
            lang={scratch.lang} setLang={scratch.setLang} langTopic="scratch-lang" langKey="scratch" canEdit={canEdit} caps={t('candidate.workspace.editorShared')} height={height} />}
    </div>
  )
}
