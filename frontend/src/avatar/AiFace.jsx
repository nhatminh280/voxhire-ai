// The AI interviewer's face (the 2D robot; `?avatar=orb` switches to the orb). `AgentFace` is what the voice screen mounts:
// in orb mode it renders the page's own orb and does nothing else. `AiFace` is the pure drawing part (the demo page uses it).
import Face2D from './Face2D.jsx'
import { avatarMode } from './mode.js'
import { useAgentMeter } from './useAgentMeter.js'
import './avatar.css'

const faceState = (s) => (['speaking', 'listening', 'thinking'].includes(s) ? s : 'idle')

export function AiFace({ state, meter, listen = 0 }) {
  return (
    <div className="ai-face-wrap">
      <div className="ai-face" role="img" aria-label="AI">
        <Face2D meter={meter} state={faceState(state)} listen={listen} />
      </div>
      <span className="ai-face-tag">AI</span>
    </div>
  )
}

export function AgentFace({ room, state, listen, fallback }) {
  const mode = avatarMode()
  const meter = useAgentMeter(room, mode !== 'orb')
  if (mode === 'orb') return fallback
  return <AiFace state={state} meter={meter} listen={listen} />
}
