import { useCallback, useEffect, useRef, useState } from 'react'
import { Room, RoomEvent, Track } from 'livekit-client'
import { authHeaders } from '@/utils/auth.js'
import { candidateHeaders } from '@/utils/candidateAuth.js'

// role 'candidate': publish mic + receive everything (the interview room).
// role 'hr' (P12): subscribe-only observer — joins mic-off, sends its JWT on
// the join-token call, and never publishes data (all HR control goes through
// the authenticated backend routes instead). P14 tier 2: with micEnabled
// (HR_VOICE_ENABLED on the backend token) the observer MAY publish their
// mic — they still join muted and unmute on demand, never a hot mic on join.
// micEnabled defaults to true for 'candidate' and false for everyone else.
//
// Camera: the candidate passes the stream it already records (cameraStream)
// and the hook publishes a CLONE of its video track, downscaled, so the HR
// observer can watch live. The clone is what LiveKit stops on disconnect —
// the recorder and the proctoring detectors keep the original. Every role
// exposes the candidate's camera as remoteVideoTrack (the observer page
// renders it; the candidate never receives their own).
const CAMERA_CONSTRAINTS = { width: { ideal: 640 }, height: { ideal: 360 }, frameRate: { max: 15 } }
const CAMERA_ENCODING = { maxBitrate: 600_000, maxFramerate: 15 }

function isCandidateCamera(track, participant) {
  return track?.kind === Track.Kind.Video &&
    !participant?.isLocal &&
    String(participant?.identity || '').startsWith('candidate-')
}

export function useLiveKit(
  interviewId,
  enabled,
  onMessage,
  onRemoteAudio,
  role = 'candidate',
  micEnabled,
  cameraStream = null,
) {
  const canMic = micEnabled ?? role === 'candidate'
  const roomRef = useRef(null)
  const onMessageRef = useRef(onMessage)
  const onRemoteAudioRef = useRef(onRemoteAudio)
  const remoteAudioTracksRef = useRef(new Set())
  const [status, setStatus] = useState('idle') // idle | connecting | connected | failed
  const [errorDetail, setErrorDetail] = useState(null)
  const [errorStatus, setErrorStatus] = useState(null)
  const [muted, setMuted] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [audioBlocked, setAudioBlocked] = useState(false)
  const [agentJoined, setAgentJoined] = useState(false)
  // Increments on every LiveKit RECONNECT (not the initial connect) — the
  // transcript backfill re-runs on each value change to catch turns missed
  // while the connection was down.
  const [reconnects, setReconnects] = useState(0)
  const [remoteVideoTrack, setRemoteVideoTrack] = useState(null)
  const [forcedMicLocked, setForcedMicLocked] = useState(false)
  const forcedMicLockedRef = useRef(false)
  const forcedMicWasEnabledRef = useRef(true)

  // Keep the callback refs fresh without re-running the effect
  useEffect(() => {
    onMessageRef.current = onMessage
  }, [onMessage])

  useEffect(() => {
    onRemoteAudioRef.current = onRemoteAudio
  }, [onRemoteAudio])

  useEffect(() => {
    if (!enabled) return

    let room = null
    let cancelled = false
    const remoteAudioTracks = remoteAudioTracksRef.current

    function attachAudioTrack(track) {
      if (track.kind !== Track.Kind.Audio || remoteAudioTracks.has(track)) return
      const element = track.attach()
      element.autoplay = true
      element.playsInline = true
      element.style.display = 'none'
      document.body.appendChild(element)
      remoteAudioTracks.add(track)
      const playAttempt = element.play?.()
      playAttempt?.catch(() => setAudioBlocked(true))
      // Feed the agent's voice into the recorder so it's captured too.
      if (track.mediaStreamTrack) onRemoteAudioRef.current?.(track.mediaStreamTrack)
    }

    function detachAudioTrack(track) {
      for (const element of track.detach()) {
        element.remove()
      }
      remoteAudioTracks.delete(track)
    }

    function attachExistingAudioTracks() {
      room.remoteParticipants.forEach((participant) => {
        participant.trackPublications.forEach((publication) => {
          if (publication.isSubscribed && publication.track) {
            if (isCandidateCamera(publication.track, participant)) {
              setRemoteVideoTrack(publication.track)
            }
            attachAudioTrack(publication.track)
          }
        })
      })
    }

    async function sendData(payload) {
      if (!room) return
      const data = new TextEncoder().encode(JSON.stringify(payload))
      await room.localParticipant.publishData(data, { reliable: true })
    }

    async function handleMicControl(msg) {
      const lockId = msg.lock_id || ''
      let ok = true
      try {
        if (msg.action === 'mute') {
          forcedMicWasEnabledRef.current = room.localParticipant.isMicrophoneEnabled
          forcedMicLockedRef.current = true
          setForcedMicLocked(true)
          if (forcedMicWasEnabledRef.current) {
            await room.localParticipant.setMicrophoneEnabled(false)
          }
          setMuted(true)
        } else if (msg.action === 'restore') {
          if (forcedMicWasEnabledRef.current) {
            await room.localParticipant.setMicrophoneEnabled(true)
            setMuted(false)
          } else {
            setMuted(true)
          }
          forcedMicLockedRef.current = false
          setForcedMicLocked(false)
        } else {
          ok = false
        }
      } catch {
        ok = false
      }

      await sendData({
        type: 'control:mic_ack',
        action: msg.action,
        lock_id: lockId,
        ok,
      }).catch(() => {})
    }

    // Resume the audio context and replay any attached elements. Safe to call
    // repeatedly; browsers only honor it inside a user gesture, so it is wired
    // to a page-wide pointer listener as well as the explicit button.
    async function unlockAudio() {
      if (!room) return
      try {
        await room.startAudio()
      } catch {
        // ignore — will retry on the next gesture
      }
      document.querySelectorAll('audio').forEach((el) => el.play?.().catch(() => {}))
      if (!cancelled) setAudioBlocked(!room.canPlaybackAudio)
    }

    async function connect() {
      try {
        setStatus('connecting')
        setAudioBlocked(false)
        const res = await fetch(
          `/api/v1/interviews/${interviewId}/join-token?role=${role}`,
          { headers: role === 'hr' ? authHeaders() : candidateHeaders(interviewId) },
        )
        if (!res.ok || cancelled) {
          if (!cancelled) {
            // The reason tells two 409s apart (another tab vs audio not ready).
            const body = await res.json().catch(() => ({}))
            setErrorDetail(body?.detail ?? null)
            setErrorStatus(res.status)
            setStatus('failed')
          }
          return
        }
        setErrorDetail(null)
        const data = await res.json()

        room = new Room({
          audioCaptureDefaults: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
          adaptiveStream: true,
        })
        if (cancelled) return
        roomRef.current = room

        room.on(RoomEvent.Disconnected, () => {
          if (!cancelled) setStatus('idle')
        })
        room.on(RoomEvent.Reconnecting, () => {
          if (!cancelled) setStatus('connecting')
        })
        room.on(RoomEvent.Reconnected, () => {
          if (cancelled) return
          setStatus('connected')
          setReconnects((n) => n + 1)
        })
        room.on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
          const local = room.localParticipant
          setSpeaking(speakers.some((s) => s.identity === local?.identity))
        })
        room.on(RoomEvent.DataReceived, (payload) => {
          try {
            const msg = JSON.parse(new TextDecoder().decode(payload))
            if (msg.type === 'control:mic') {
              handleMicControl(msg)
              return
            }
            onMessageRef.current?.(msg)
          } catch {
            // ignore malformed messages
          }
        })
        room.on(RoomEvent.TrackSubscribed, (track, _publication, participant) => {
          if (isCandidateCamera(track, participant)) setRemoteVideoTrack(track)
          attachAudioTrack(track)
          if (track.kind === Track.Kind.Audio && !participant.isLocal) {
            setAgentJoined(true)
          }
        })
        room.on(RoomEvent.TrackUnsubscribed, (track, _publication, participant) => {
          if (isCandidateCamera(track, participant)) {
            setRemoteVideoTrack((current) => (current === track ? null : current))
          }
          detachAudioTrack(track)
          if (track.kind === Track.Kind.Audio && !participant.isLocal) {
            const hasOtherAgentAudio = Array.from(room.remoteParticipants.values()).some(
              (p) => p.identity !== participant.identity &&
                Array.from(p.trackPublications.values()).some(
                  (pub) => pub.isSubscribed && pub.track?.kind === Track.Kind.Audio
                )
            )
            if (!hasOtherAgentAudio) setAgentJoined(false)
          }
        })
        room.on(RoomEvent.AudioPlaybackStatusChanged, () => {
          setAudioBlocked(!room.canPlaybackAudio)
        })

        await room.connect(data.livekit_url, data.token)
        if (cancelled) {
          room.disconnect()
          return
        }

        attachExistingAudioTracks()
        await room.startAudio().catch(() => setAudioBlocked(true))
        // Only the candidate auto-publishes a live mic on join. The HR
        // observer joins mic-off even when micEnabled (P14): their token CAN
        // publish the mic, but only an explicit unmute starts it — never a
        // hot mic on join.
        if (role === 'candidate') {
          await room.localParticipant.setMicrophoneEnabled(true)
          setMuted(false)
        } else {
          setMuted(true)
        }
        setStatus('connected')
      } catch (err) {
        console.error('[useLiveKit] connection error:', err)
        if (!cancelled) setStatus('failed')
      }
    }

    // Any user gesture on the page resumes blocked audio playback. Browsers
    // ignore the post-connect startAudio() because it lands outside a gesture,
    // so this is what actually unblocks the agent's voice on the first click.
    const onGesture = () => unlockAudio()
    document.addEventListener('pointerdown', onGesture)

    connect()

    return () => {
      cancelled = true
      document.removeEventListener('pointerdown', onGesture)
      Array.from(remoteAudioTracks).forEach((track) => detachAudioTrack(track))
      room?.disconnect()
      roomRef.current = null
      setStatus('idle')
      setErrorDetail(null)
      setErrorStatus(null)
      setMuted(false)
      setSpeaking(false)
      setAudioBlocked(false)
      setAgentJoined(false)
      setForcedMicLocked(false)
      setReconnects(0)
      setRemoteVideoTrack(null)
      forcedMicLockedRef.current = false
      forcedMicWasEnabledRef.current = true
    }
  }, [interviewId, enabled, role, canMic])

  // Candidate camera → room (for the HR observer). Runs once the room is
  // connected and the recorder's stream exists, whichever comes last; the
  // SDK re-publishes on its own after a reconnect.
  const cameraTrack = role === 'candidate'
    ? cameraStream?.getVideoTracks?.()[0] ?? null
    : null
  useEffect(() => {
    const room = roomRef.current
    if (status !== 'connected' || !room || !cameraTrack) return
    if (cameraTrack.readyState === 'ended') return
    let cancelled = false
    const clone = cameraTrack.clone()
    clone.applyConstraints?.(CAMERA_CONSTRAINTS)?.catch?.(() => {})
    const unpublish = () => {
      // Async in the SDK, and the room may already be gone: never throw.
      Promise.resolve()
        .then(() => room.localParticipant.unpublishTrack(clone, true))
        .catch(() => {})
    }
    room.localParticipant
      .publishTrack(clone, {
        source: Track.Source.Camera,
        name: 'camera',
        simulcast: false,
        videoEncoding: CAMERA_ENCODING,
      })
      .then(() => {
        if (cancelled) unpublish() // cleaned up while the publish was in flight
      })
      .catch((err) => {
        // Never block the interview over the observer feed.
        if (!cancelled) console.warn('[useLiveKit] camera publish failed:', err)
      })
    return () => {
      cancelled = true
      unpublish()
      clone.stop()
    }
  }, [status, cameraTrack])

  const toggleMute = useCallback(async () => {
    const room = roomRef.current
    // Candidate always; HR observer only when micEnabled (P14 tier 2) —
    // with the flag off their token cannot publish and the toggle is a no-op.
    if (!canMic) return
    if (!room || status !== 'connected' || forcedMicLockedRef.current) return
    const isEnabled = room.localParticipant.isMicrophoneEnabled
    try {
      await room.localParticipant.setMicrophoneEnabled(!isEnabled)
      setMuted(isEnabled)
    } catch (err) {
      // Mic permission denied or the publish rejected: the mic state is
      // unchanged — keep the button truthful instead of silently flipping
      // the label (the observer sees it still reads the old state).
      console.error('[useLiveKit] mic toggle failed:', err)
      setMuted(room.localParticipant.isMicrophoneEnabled)
    }
  }, [status, canMic])

  const enableAudio = useCallback(async () => {
    const room = roomRef.current
    if (!room || status !== 'connected') return
    await room.startAudio().catch(() => setAudioBlocked(true))
    document.querySelectorAll('audio').forEach((el) => el.play?.().catch(() => {}))
    setAudioBlocked(!room.canPlaybackAudio)
  }, [status])

  // A data message from this participant (e.g. the candidate's "Done" button,
  // task 3.17b). Best-effort: false when not connected or the publish failed.
  const sendData = useCallback(async (payload) => {
    const room = roomRef.current
    if (!room || status !== 'connected') return false
    try {
      await room.localParticipant.publishData(
        new TextEncoder().encode(JSON.stringify(payload)), { reliable: true })
      return true
    } catch {
      return false
    }
  }, [status])

  return { status, errorDetail, errorStatus, muted, speaking, audioBlocked, agentJoined, forcedMicLocked, reconnects, remoteVideoTrack, toggleMute, enableAudio, sendData }
}
