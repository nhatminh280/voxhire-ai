import { Icon } from '@/components/icons.jsx'
import { useMicLevel } from '@/hooks/useMediaPreview.js'
import VideoTile from './VideoTile.jsx'

// The lobby's camera + microphone check: the preview, a live mic meter, and
// a button to (re)try when the devices are not on yet.
export default function DeviceCheck({ stream, error, onStart, name }) {
  const level = useMicLevel(stream)
  return (
    <div className="call-lobby">
      <VideoTile stream={stream} name={name || 'You'} label="preview" mirror size="big" />
      <div className="call-meter" title="Microphone level">
        <span style={{ width: `${Math.round(level * 100)}%` }} />
      </div>
      <p className="call-hint" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <Icon name="mic" size={13} />
        {stream ? 'Speak: the bar moves when your microphone picks you up.' : 'Your camera and microphone are off.'}
      </p>
      {!stream && (
        <button type="button" className="btn btn--ghost" onClick={onStart}>
          <Icon name="video" size={14} /> Turn on camera and microphone
        </button>
      )}
      {error && <p className="call-error">{error}</p>}
    </div>
  )
}
