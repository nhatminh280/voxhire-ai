import { Icon } from '@/components/icons.jsx'

// The call's bottom bar: microphone and camera toggles, plus page actions.
export default function CallControls({ micOn, camOn, onToggleMic, onToggleCam, disabled = false, children }) {
  return (
    <div className="call-controls">
      <button
        type="button"
        className={`call-btn${micOn ? '' : ' is-off'}`}
        onClick={onToggleMic}
        disabled={disabled}
        aria-pressed={!micOn}
        title={micOn ? 'Mute your microphone' : 'Unmute your microphone'}
      >
        <Icon name={micOn ? 'mic' : 'mute'} size={16} />
        {micOn ? 'Mic on' : 'Mic off'}
      </button>
      <button
        type="button"
        className={`call-btn${camOn ? '' : ' is-off'}`}
        onClick={onToggleCam}
        disabled={disabled}
        aria-pressed={!camOn}
        title={camOn ? 'Turn your camera off' : 'Turn your camera on'}
      >
        <Icon name="video" size={16} />
        {camOn ? 'Camera on' : 'Camera off'}
      </button>
      {children}
    </div>
  )
}
