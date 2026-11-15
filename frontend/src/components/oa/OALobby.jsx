import { useEffect, useRef, useState } from 'react'
import { Icon, Spinner } from '@/components/icons.jsx'
import { MIN_DESKTOP_WIDTH, isDesktopViewport } from '@/utils/oaTest.js'

function cameraErrorText(error) {
  if (error?.name === 'NotAllowedError') {
    return 'Camera access was blocked. Allow the camera and microphone for this site in your browser settings, then try again.'
  }
  if (error?.name === 'NotFoundError') return 'No camera or microphone was found. Connect one and try again.'
  return 'The camera could not be started. Close other apps that use it and try again.'
}

function detectDesktop() {
  try {
    return isDesktopViewport(window.innerWidth, window.matchMedia?.('(pointer: coarse)')?.matches ?? false)
  } catch {
    return true
  }
}

function Rule({ icon, children }) {
  return (
    <li style={{ display: 'flex', gap: 12, alignItems: 'flex-start' }}>
      <span style={{ color: 'var(--color-accent)', flexShrink: 0, marginTop: 2 }}>
        <Icon name={icon} size={18} />
      </span>
      <span>{children}</span>
    </li>
  )
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

// The OA lobby: what the test is, the rules, a camera check and the consent,
// then "Start test" (the page acquires the lease, starts the recording and
// POSTs /oa/start).
export default function OALobby({ view, onStart, busy = false, error = null }) {
  const [stream, setStream] = useState(null)
  const [cameraError, setCameraError] = useState('')
  const [asking, setAsking] = useState(false)
  const [consent, setConsent] = useState(false)
  const [desktop] = useState(detectDesktop)
  const videoRef = useRef(null)

  // The preview stream is the lobby's own; it stops when the lobby closes.
  useEffect(() => {
    const el = videoRef.current
    if (el) el.srcObject = stream
    return () => stream?.getTracks().forEach((track) => track.stop())
  }, [stream])

  async function enableCamera() {
    setCameraError('')
    setAsking(true)
    try {
      setStream(await navigator.mediaDevices.getUserMedia({ video: true, audio: true }))
    } catch (e) {
      setCameraError(cameraErrorText(e))
    } finally {
      setAsking(false)
    }
  }

  const quiz = view?.counts?.quiz ?? 0
  const tasks = view?.counts?.tasks ?? 0
  const scheduled = view?.scheduled_at ? new Date(view.scheduled_at) : null
  const ready = Boolean(stream) && consent && desktop && !busy

  return (
    <div style={{ minHeight: '100vh', background: 'var(--color-bg)', padding: '40px 24px' }}>
      <div style={{ maxWidth: 980, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 24 }}>
        <header>
          <div style={{ fontSize: 12, letterSpacing: '0.12em', textTransform: 'uppercase', color: 'var(--color-accent)' }}>
            Online assessment
          </div>
          <h1 style={{ margin: '6px 0 4px', fontSize: 28, color: 'var(--color-text)' }}>
            {view?.position || 'Technical assessment'}
          </h1>
          <p style={{ margin: 0, color: 'var(--ink-2)' }}>
            {view?.candidate_name ? `Hello ${view.candidate_name}. ` : ''}
            Read the rules, check your camera, then start when you are ready.
            {scheduled && ` Scheduled for ${scheduled.toLocaleString()}.`}
          </p>
        </header>

        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.15fr) minmax(0, 1fr)', gap: 20 }}>
          <section className="card" style={{ padding: 24 }}>
            <h2 style={{ margin: '0 0 16px', fontSize: 16, color: 'var(--color-text)' }}>Before you start</h2>
            <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column',
              gap: 14, fontSize: 14, lineHeight: 1.6, color: 'var(--ink-2)' }}>
              <Rule icon="clock">
                <strong style={{ color: 'var(--color-text)' }}>{view?.minutes ?? 0} minutes</strong> in total.
                The timer starts when you press <em>Start test</em> and keeps running if you reload or close the page.
              </Rule>
              <Rule icon="doc">
                {plural(quiz, 'multiple-choice question')} and {plural(tasks, 'coding task')} (Python 3).
                Run the example tests as often as you like; hidden tests are run when you submit.
              </Rule>
              <Rule icon="refresh">
                Your answers are saved automatically. When the time runs out, the test is submitted for you.
              </Rule>
              <Rule icon="video">
                Your camera and microphone are recorded and proctoring is on during the test: looking away,
                another person or a phone in view, and leaving the test tab are logged for the hiring team.
              </Rule>
              <Rule icon="screen">
                Use one screen on a desktop or laptop. Do not switch to other tabs or applications.
              </Rule>
            </ul>
          </section>

          <section className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 14 }}>
            <h2 style={{ margin: 0, fontSize: 16, color: 'var(--color-text)' }}>Camera check</h2>
            <div style={{ position: 'relative', aspectRatio: '16 / 9', borderRadius: 12, overflow: 'hidden',
              background: '#000', border: '1px solid var(--color-border)', display: 'grid', placeItems: 'center' }}>
              <video ref={videoRef} autoPlay playsInline muted aria-label="Your camera preview"
                style={{ width: '100%', height: '100%', objectFit: 'cover', transform: 'scaleX(-1)',
                  display: stream ? 'block' : 'none' }} />
              {!stream && (
                <button type="button" className="btn btn--ghost" onClick={enableCamera} disabled={asking}>
                  {asking ? <Spinner size={16} /> : <Icon name="video" size={16} />}
                  Turn on camera
                </button>
              )}
            </div>
            {cameraError && <p role="alert" style={{ margin: 0, fontSize: 13, color: '#ff6b6b' }}>{cameraError}</p>}
            {stream && (
              <p style={{ margin: 0, fontSize: 13, color: 'var(--color-accent)' }}>
                Camera and microphone are on. Keep your face in the frame during the test.
              </p>
            )}
            <label style={{ display: 'flex', gap: 10, alignItems: 'flex-start', fontSize: 13.5, lineHeight: 1.5,
              color: 'var(--ink-2)', cursor: 'pointer' }}>
              <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)}
                style={{ marginTop: 3, accentColor: 'var(--green-500)' }} />
              I understand and agree that my camera and microphone are recorded and my activity is monitored
              during this test.
            </label>
            {!desktop && (
              <p role="alert" style={{ margin: 0, fontSize: 13, color: '#fbbf24' }}>
                Please open this test on a desktop or laptop computer (a window at least {MIN_DESKTOP_WIDTH} px wide).
              </p>
            )}
            {error && <p role="alert" style={{ margin: 0, fontSize: 13, color: '#ff6b6b' }}>{error}</p>}
            <button type="button" className="btn btn--primary" onClick={onStart} disabled={!ready}>
              {busy ? <Spinner size={16} /> : <Icon name="spark" size={16} />}
              {busy ? 'Starting…' : 'Start test'}
            </button>
          </section>
        </div>
      </div>
    </div>
  )
}
