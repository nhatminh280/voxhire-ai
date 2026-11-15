import { useEffect, useRef } from 'react'
import { Icon } from '@/components/icons.jsx'

function initials(name) {
  const words = String(name || '').trim().split(/\s+/).filter(Boolean)
  return words.slice(-2).map((w) => w[0].toUpperCase()).join('') || '?'
}

// One person in a call: a LiveKit video track (someone else) or a local
// MediaStream (the self view); their initials while the camera is off.
export default function VideoTile({
  track = null, stream = null, name, label, micMuted = false, speaking = false, mirror = false, size = 'small',
}) {
  const ref = useRef(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return undefined
    if (track) {
      track.attach(el)
      return () => {
        track.detach(el)
      }
    }
    el.srcObject = stream
    return () => {
      el.srcObject = null
    }
  }, [track, stream])

  return (
    <figure className={`call-tile call-tile--${size}${speaking ? ' is-speaking' : ''}`}>
      {track || stream ? (
        <video ref={ref} className={`call-tile__video${mirror ? ' is-mirror' : ''}`} autoPlay playsInline muted />
      ) : (
        <div className="call-tile__empty"><span>{initials(name)}</span></div>
      )}
      <figcaption className="call-tile__name">
        {micMuted && <Icon name="mute" size={12} />}
        {name}
        {label && <span className="call-tile__label">· {label}</span>}
      </figcaption>
    </figure>
  )
}
