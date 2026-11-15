import { useCallback, useEffect, useRef, useState } from 'react'
import { ConnectionState, Room, RoomEvent, Track } from 'livekit-client'
import { NOTEPAD_TOPIC } from '@/utils/notepadSync.js'

const VIDEO_ENCODING = { maxBitrate: 900_000, maxFramerate: 24 }

function connected(room) {
  return room && room.state === ConnectionState.Connected ? room : null
}

// The remote participants as plain objects the tiles render.
function snapshot(room) {
  return Array.from(room.remoteParticipants.values()).map((p) => {
    const camera = p.getTrackPublication(Track.Source.Camera)
    const mic = p.getTrackPublication(Track.Source.Microphone)
    return {
      identity: p.identity,
      name: p.name || p.identity,
      videoTrack: camera?.isSubscribed && !camera.isMuted ? camera.track ?? null : null,
      micMuted: !mic || mic.isMuted,
      speaking: p.isSpeaking,
    }
  })
}

// A two-way LiveKit call (SOW-13 P4) — the candidate's CallRoom and the
// interviewer's room. Joins with `connection` ({url, token}; null = not
// joined), publishes CLONES of `localStream`'s camera and mic (the caller
// keeps the originals for its recorder / proctoring / preview), plays every
// remote voice, and carries data messages: JSON on the default topic
// (`onData(msg, fromIdentity | null)`, null = the server) and the shared
// notepad's binary frames on topic "notepad" (`onNotepad(bytes, from)`).
// `micTrack` is the published mic clone (muting it records silence);
// `onRemoteAudio(mediaStreamTrack)` hears of every remote voice (the
// candidate's camera recording mixes them in).
export function useCallRoom({ connection, localStream, onData, onNotepad, onParticipantJoined, onRemoteAudio }) {
  const roomRef = useRef(null)
  const handlersRef = useRef({ onData, onNotepad, onParticipantJoined, onRemoteAudio })
  const micOnRef = useRef(true)
  const camOnRef = useRef(true)
  const [state, setState] = useState({ connection: null, status: 'idle' })
  const [participants, setParticipants] = useState([])
  const [micOn, setMicOn] = useState(true)
  const [camOn, setCamOn] = useState(true)
  const [micTrack, setMicTrack] = useState(null)
  const [audioBlocked, setAudioBlocked] = useState(false)
  const [reconnects, setReconnects] = useState(0)
  // Joined but the camera / mic could not be published (permissions, a
  // token without the grant): shown on screen, never only in the console.
  const [publishError, setPublishError] = useState(null)

  useEffect(() => {
    handlersRef.current = { onData, onNotepad, onParticipantJoined, onRemoteAudio }
  }, [onData, onNotepad, onParticipantJoined, onRemoteAudio])

  useEffect(() => {
    if (!connection?.url || !connection?.token || !localStream) return undefined
    let cancelled = false
    const room = new Room({ adaptiveStream: true, dynacast: true })
    roomRef.current = room
    const audioElements = new Map()
    const setStatus = (status) => {
      if (!cancelled) setState({ connection, status })
    }
    const refresh = () => {
      if (!cancelled) setParticipants(snapshot(room))
    }
    const attachAudio = (track) => {
      if (track.kind !== Track.Kind.Audio || audioElements.has(track)) return
      const element = track.attach()
      element.style.display = 'none'
      document.body.appendChild(element)
      audioElements.set(track, element)
      element.play?.()?.catch(() => !cancelled && setAudioBlocked(true))
      if (track.mediaStreamTrack) handlersRef.current.onRemoteAudio?.(track.mediaStreamTrack)
    }
    const detachAudio = (track) => {
      track.detach().forEach((element) => element.remove())
      audioElements.delete(track)
    }

    room
      .on(RoomEvent.ParticipantConnected, (participant) => {
        refresh()
        handlersRef.current.onParticipantJoined?.(participant.identity)
      })
      .on(RoomEvent.ParticipantDisconnected, refresh)
      .on(RoomEvent.TrackSubscribed, (track) => {
        attachAudio(track)
        refresh()
      })
      .on(RoomEvent.TrackUnsubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) detachAudio(track)
        refresh()
      })
      .on(RoomEvent.TrackMuted, refresh)
      .on(RoomEvent.TrackUnmuted, refresh)
      .on(RoomEvent.ActiveSpeakersChanged, refresh)
      .on(RoomEvent.ParticipantNameChanged, refresh)
      .on(RoomEvent.Reconnecting, () => setStatus('reconnecting'))
      .on(RoomEvent.Reconnected, () => {
        setStatus('connected')
        if (!cancelled) setReconnects((n) => n + 1)
      })
      .on(RoomEvent.Disconnected, () => setStatus('disconnected'))
      .on(RoomEvent.AudioPlaybackStatusChanged, () => {
        if (!cancelled) setAudioBlocked(!room.canPlaybackAudio)
      })
      .on(RoomEvent.DataReceived, (payload, participant, _kind, topic) => {
        if (topic === NOTEPAD_TOPIC) {
          if (participant) handlersRef.current.onNotepad?.(payload, participant.identity)
          return
        }
        let msg
        try {
          msg = JSON.parse(new TextDecoder().decode(payload))
        } catch {
          return // not JSON: not for this page
        }
        handlersRef.current.onData?.(msg, participant?.identity ?? null)
      })

    const video = localStream.getVideoTracks()[0]?.clone() ?? null
    const audio = localStream.getAudioTracks()[0]?.clone() ?? null

    async function publish() {
      const local = room.localParticipant
      if (audio) {
        const pub = await local.publishTrack(audio, { source: Track.Source.Microphone, name: 'microphone' })
        if (!micOnRef.current) await pub.mute()
      }
      if (video) {
        const pub = await local.publishTrack(video, {
          source: Track.Source.Camera, name: 'camera', simulcast: false, videoEncoding: VIDEO_ENCODING,
        })
        if (!camOnRef.current) await pub.mute()
      }
    }

    async function join() {
      try {
        await room.connect(connection.url, connection.token)
      } catch (err) {
        console.error('[call] could not connect:', err)
        setStatus('failed')
        return
      }
      if (cancelled) {
        room.disconnect()
        return
      }
      room.remoteParticipants.forEach((participant) => {
        participant.trackPublications.forEach((pub) => pub.track && attachAudio(pub.track))
      })
      await room.startAudio().catch(() => {})
      if (cancelled) return
      setAudioBlocked(!room.canPlaybackAudio)
      try {
        await publish()
        if (!cancelled) setPublishError(null)
      } catch (err) {
        console.warn('[call] could not publish camera / microphone:', err) // still in the call
        if (!cancelled) {
          setPublishError('Your camera or microphone could not be shared with the call. '
            + 'Check the browser permissions, then reconnect.')
        }
      }
      if (cancelled) return
      setMicTrack(audio)
      setStatus('connected')
      refresh()
    }

    // Browsers only start audio inside a gesture: any click unblocks it.
    const unlock = () => {
      room.startAudio().catch(() => {})
      audioElements.forEach((element) => element.play?.()?.catch(() => {}))
    }
    document.addEventListener('pointerdown', unlock)
    join()

    return () => {
      cancelled = true
      document.removeEventListener('pointerdown', unlock)
      audioElements.forEach((element) => element.remove())
      room.disconnect()
      video?.stop()
      audio?.stop()
      if (roomRef.current === room) roomRef.current = null
      setState({ connection: null, status: 'idle' })
      setMicTrack(null)
      setParticipants([])
      setAudioBlocked(false)
    }
  }, [connection, localStream])

  // Before the first event of this connection, a join in progress.
  const status = !connection
    ? 'idle'
    : state.connection === connection ? state.status : 'connecting'

  const toggleMic = useCallback(async () => {
    const next = !micOnRef.current
    micOnRef.current = next
    setMicOn(next)
    const pub = roomRef.current?.localParticipant.getTrackPublication(Track.Source.Microphone)
    try {
      if (pub) await (next ? pub.unmute() : pub.mute())
    } catch (err) {
      console.warn('[call] mic toggle failed:', err)
    }
  }, [])

  const toggleCam = useCallback(async () => {
    const next = !camOnRef.current
    camOnRef.current = next
    setCamOn(next)
    const pub = roomRef.current?.localParticipant.getTrackPublication(Track.Source.Camera)
    try {
      if (pub) await (next ? pub.unmute() : pub.mute())
    } catch (err) {
      console.warn('[call] camera toggle failed:', err)
    }
  }, [])

  const enableAudio = useCallback(async () => {
    const room = roomRef.current
    if (!room) return
    await room.startAudio().catch(() => {})
    setAudioBlocked(!room.canPlaybackAudio)
  }, [])

  // A JSON data message to everyone, or to one identity. false = not sent.
  const sendJson = useCallback(async (payload, to) => {
    const room = connected(roomRef.current)
    if (!room) return false
    try {
      await room.localParticipant.publishData(new TextEncoder().encode(JSON.stringify(payload)), {
        reliable: true,
        ...(to ? { destinationIdentities: [to] } : {}),
      })
      return true
    } catch {
      return false
    }
  }, [])

  // A notepad frame (utils/notepadSync.js transport). Throws when offline.
  const sendNotepad = useCallback((bytes, to) => {
    const room = connected(roomRef.current)
    if (!room) throw new Error('not connected')
    room.localParticipant
      .publishData(bytes, { reliable: true, topic: NOTEPAD_TOPIC, ...(to ? { destinationIdentities: [to] } : {}) })
      .catch(() => {})
  }, [])

  return {
    status, participants, micOn, camOn, micTrack, audioBlocked, reconnects, publishError,
    toggleMic, toggleCam, enableAudio, sendJson, sendNotepad,
  }
}
