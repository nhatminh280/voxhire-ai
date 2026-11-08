import { useEffect, useRef } from 'react'
import { Icon } from '@/components/icons.jsx'

// The candidate's live camera on the HR observer page. `track` is the
// LiveKit RemoteVideoTrack from useLiveKit (null until the candidate's
// browser publishes it, and again after they leave).
export default function CandidateCamera({ track }) {
  const videoRef = useRef(null)

  useEffect(() => {
    const el = videoRef.current
    if (!el || !track) return undefined
    track.attach(el)
    return () => {
      track.detach(el)
    }
  }, [track])

  return (
    <figure className="cam">
      <div className="cam__frame">
        {track ? (
          <video ref={videoRef} className="cam__video" autoPlay playsInline muted />
        ) : (
          <div className="cam__empty">
            <Icon name="video" size={20} />
            <span>Waiting for the candidate&apos;s camera…</span>
          </div>
        )}
      </div>
      <figcaption className="cam__label">Candidate camera</figcaption>
    </figure>
  )
}
