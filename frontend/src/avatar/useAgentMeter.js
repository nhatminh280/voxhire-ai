// A meter fed by the AI's remote audio track in the LiveKit room (the same track ScreeningVoice plays).
import { useEffect, useState } from 'react'
import { RoomEvent, Track } from 'livekit-client'
import { createMeter } from './meter.js'

export function useAgentMeter(room, enabled) {
  const [meter] = useState(createMeter)
  useEffect(() => {
    if (!enabled || !room) return undefined
    let current = null
    const sync = () => {
      const t = [...room.remoteParticipants.values()]
        .flatMap((p) => [...p.audioTrackPublications.values()])
        .find((pub) => pub.track && pub.source === Track.Source.Microphone)?.track?.mediaStreamTrack
      if (!t || t === current) return
      current = t
      meter.useStream(new MediaStream([t]))
    }
    sync()
    const evs = [RoomEvent.TrackSubscribed, RoomEvent.TrackUnsubscribed, RoomEvent.ParticipantDisconnected]
    evs.forEach((e) => room.on(e, sync))
    return () => { evs.forEach((e) => room.off(e, sync)); meter.close() }
  }, [room, enabled, meter])
  return meter
}
