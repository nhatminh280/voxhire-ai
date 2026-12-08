// LiveKit call: connection hook + tile grid + mic / cam controls (SOW-06 §2 video layout).
import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { Room, RoomEvent, Track } from 'livekit-client'
import { client, errText } from '../lib/api.js'
import { getCamMic, mediaErrorText } from '../lib/media.js'
import { useT } from '../i18n/I18nProvider.jsx'
import { Avatar, Pill } from './ui.jsx'

const BUMP_EVENTS = [
  RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected, RoomEvent.TrackSubscribed, RoomEvent.TrackUnsubscribed,
  RoomEvent.TrackMuted, RoomEvent.TrackUnmuted, RoomEvent.LocalTrackPublished, RoomEvent.LocalTrackUnpublished,
  RoomEvent.ActiveSpeakersChanged, RoomEvent.ParticipantNameChanged, RoomEvent.Reconnecting, RoomEvent.Reconnected,
]
const enc = new TextEncoder()
const dec = new TextDecoder()

/**
 * Joins the phase's LiveKit room. `stream` (optional) = an existing camera + mic stream to publish
 * (the candidate reuses the lobby stream so recording and proctoring see the same tracks).
 */
export function useLiveKit({ sid, token, enabled = true, publish = true, stream = null }) {
  const { t } = useT()
  const tRef = useRef(t) // read at error time: a language switch must not reconnect the room
  tRef.current = t
  const [room, setRoom] = useState(null)
  const [state, setState] = useState('idle') // idle | connecting | connected | reconnecting | disconnected | error
  const [error, setError] = useState(null)
  const [, bump] = useReducer((x) => x + 1, 0)

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    let own = null
    const r = new Room({ adaptiveStream: true, dynacast: true })
    BUMP_EVENTS.forEach((e) => r.on(e, bump))
    r.on(RoomEvent.Reconnecting, () => setState('reconnecting'))
    r.on(RoomEvent.Reconnected, () => setState('connected'))
    r.on(RoomEvent.Disconnected, () => !cancelled && setState('disconnected'))
    ;(async () => {
      try {
        setState('connecting')
        setError(null)
        const { url, token: lk } = await client(token).post(`/room/${sid}/livekit`)
        if (cancelled) return
        await r.connect(url, lk)
        if (cancelled) return
        setRoom(r)
        setState('connected')
        if (publish) {
          let s = stream
          if (!s) {
            try { own = s = await getCamMic() } catch (e) { setError(mediaErrorText(e, tRef.current)) }
          }
          if (cancelled || !s) return
          const v = s.getVideoTracks()[0]
          const a = s.getAudioTracks()[0]
          if (v) await r.localParticipant.publishTrack(v, { source: Track.Source.Camera, simulcast: true })
          if (a) await r.localParticipant.publishTrack(a, { source: Track.Source.Microphone })
          bump()
        }
      } catch (e) {
        if (cancelled) return
        setError(e?.status ? errText(e, tRef.current) : (e?.message || String(e)))
        setState('error')
      }
    })()
    return () => {
      cancelled = true
      r.disconnect(!stream) // never stop a stream we were handed (recording uses it)
      own?.getTracks().forEach((t) => t.stop())
      setRoom(null)
    }
  }, [sid, token, enabled, publish, stream])

  const send = useCallback((topic, obj, destinationIdentities) => {
    if (!room || room.state !== 'connected') return
    room.localParticipant.publishData(enc.encode(JSON.stringify(obj)), { reliable: true, topic, destinationIdentities }).catch(() => {})
  }, [room])

  return { room, state, error, send }
}

/** Subscribe to JSON data messages of one topic. */
export function useData(room, topic, fn) {
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => {
    if (!room) return
    const h = (payload, participant, _kind, t) => {
      if (t !== topic) return
      try { ref.current(JSON.parse(dec.decode(payload)), participant) } catch { /* bad frame */ }
    }
    room.on(RoomEvent.DataReceived, h)
    return () => room.off(RoomEvent.DataReceived, h)
  }, [room, topic])
}

export const isCandidate = (p) => p?.identity === 'candidate' || !!p?.identity?.startsWith('candidate-')
export const remotes = (room) => (room ? [...room.remoteParticipants.values()] : [])

function Tile({ p, local, big, label }) {
  const { t } = useT()
  const vref = useRef(null)
  const aref = useRef(null)
  const cam = p.getTrackPublication(Track.Source.Camera)
  const mic = p.getTrackPublication(Track.Source.Microphone)
  const vtrack = cam?.track
  const atrack = mic?.track
  const camOn = !!vtrack && !cam.isMuted
  useEffect(() => {
    if (!vtrack || !vref.current) return
    vtrack.attach(vref.current)
    const el = vref.current
    return () => vtrack.detach(el)
  }, [vtrack])
  useEffect(() => {
    if (local || !atrack || !aref.current) return
    atrack.attach(aref.current)
    const el = aref.current
    return () => atrack.detach(el)
  }, [atrack, local])
  const name = p.name || p.identity
  return (
    <div className={`tile ${big ? 'big' : ''} ${p.isSpeaking ? 'speaking' : ''}`}>
      <video ref={vref} autoPlay playsInline muted className={local ? 'mirror' : ''} style={{ visibility: camOn ? 'visible' : 'hidden' }} />
      {!camOn && <div className="tile-off"><Avatar name={name} /></div>}
      {!local && <audio ref={aref} autoPlay />}
      <span className="name">{label || name}{local ? ` ${t('candidate.call.you')}` : ''}{mic?.isMuted || !atrack ? ` · ${t('candidate.call.muted')}` : ''}</span>
    </div>
  )
}

/** Tiles. layout = 'candidate' (interviewers grid + self) | 'interviewer' (candidate large, colleagues small). */
export function CallStage({ room, layout = 'candidate', compact }) {
  const { t } = useT()
  if (!room) return <div className="tiles"><div className="tile skeleton" /></div>
  const others = remotes(room)
  const me = room.localParticipant
  const iPublish = me.getTrackPublication(Track.Source.Camera) || me.getTrackPublication(Track.Source.Microphone)
  if (layout === 'interviewer') {
    const cand = others.find(isCandidate)
    const colleagues = others.filter((p) => !isCandidate(p))
    return (
      <div className={`stage ${compact ? 'compact' : ''}`}>
        {cand ? <Tile p={cand} big label={t('candidate.call.candidateTile', { name: cand.name || t('candidate.call.candidate') })} />
          : <div className="tile big tile-wait"><span className="spinner" /><span className="muted">{t('candidate.call.waitCandidate')}</span></div>}
        <div className="stage-strip">
          {iPublish && <Tile p={me} local />}
          {colleagues.map((p) => <Tile key={p.identity} p={p} />)}
        </div>
      </div>
    )
  }
  return (
    <div className={`tiles cand-tiles ${compact ? 'compact' : ''}`}>
      {others.length === 0 && <div className="tile tile-wait"><span className="spinner" /><span className="muted">{t('candidate.call.waitInterviewer')}</span></div>}
      {others.map((p) => <Tile key={p.identity} p={p} />)}
      <Tile p={me} local />
    </div>
  )
}

const Ico = ({ d, off }) => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {d}{off && <line x1="3" y1="3" x2="21" y2="21" />}
  </svg>
)
const MIC = <><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></>
const CAM = <><rect x="3" y="6" width="13" height="12" rx="2" /><path d="M16 10l5-3v10l-5-3z" /></>

export function CallControls({ room, state, children }) {
  const { t } = useT()
  const [, bump] = useReducer((x) => x + 1, 0)
  if (!room) return null
  const me = room.localParticipant
  const mic = me.getTrackPublication(Track.Source.Microphone)
  const cam = me.getTrackPublication(Track.Source.Camera)
  const toggle = async (pub) => { if (!pub) return; await (pub.isMuted ? pub.unmute() : pub.mute()); bump() }
  return (
    <div className="call-controls">
      {mic && <button className={`btn icon ${mic.isMuted ? 'danger' : ''}`} onClick={() => toggle(mic)} aria-pressed={!mic.isMuted} title={mic.isMuted ? t('candidate.call.unmute') : t('candidate.call.mute')} aria-label={t('candidate.call.mic')}><Ico d={MIC} off={mic.isMuted} /></button>}
      {cam && <button className={`btn icon ${cam.isMuted ? 'danger' : ''}`} onClick={() => toggle(cam)} aria-pressed={!cam.isMuted} title={cam.isMuted ? t('candidate.call.camOn') : t('candidate.call.camOff')} aria-label={t('candidate.call.cam')}><Ico d={CAM} off={cam.isMuted} /></button>}
      <Pill tone={state === 'connected' ? 'ok' : state === 'reconnecting' ? 'human' : 'danger'} dot live={state === 'connected'}>{t(`candidate.call.state.${state}`)}</Pill>
      {children}
    </div>
  )
}
