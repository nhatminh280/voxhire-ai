// Candidate side of a live call (Phase 2 human mode, Phase 3): tiles, the station's problem + notepad
// in Coding, the free workspace, recording, proctoring (Phase 3; Phase 2 too when the backend says so, #29), own speech
// transcript.
import { useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { client } from '../lib/api.js'
import { speechLang } from '../lib/media.js'
import { proctoringOn } from '../lib/phase.js'
import { useProctoring } from '../lib/proctor.js'
import { useRecorder } from '../lib/recorder.js'
import { useTranscriptPoster } from '../lib/speech.js'
import { CallControls, CallStage, useData, useLiveKit } from '../components/CallStage.jsx'
import Notepad from '../components/Notepad.jsx'
import { useScratch, useWorkspaceState, Workspace, WorkspaceButton } from '../components/Workspace.jsx'
import { Button, Pill, Segmented } from '../components/ui.jsx'
import { useT } from '../i18n/I18nProvider.jsx'
import { CandidateBar, StatusPage } from './CandidateEntry.jsx'

export default function CallRoom({ sid, token, info, stream, onDone }) {
  const { t } = useT()
  const api = useMemo(() => client(token), [token])
  const { room, state, error } = useLiveKit({ sid, token, publish: true, stream })
  const connected = !!room
  const [segment, setSegment] = useState(null)
  const [ended, setEnded] = useState(false)
  const [tab, setTab] = useState('problem')
  const vref = useRef(null)
  const phase3 = info.type === 'interview'
  const proctored = proctoringOn(info) // live warnings to the interviewers stay Phase 3 only

  const recState = useRecorder({ sid, token, stream, enabled: connected && !ended })
  useProctoring({ sid, token, enabled: connected && !ended && proctored, aiVision: info.ai_vision, videoEl: vref, profile: info.proctoring })
  useTranscriptPoster({ sid, token, enabled: connected && !ended, lang: speechLang(info.language) })
  useEffect(() => { if (vref.current && stream) vref.current.srcObject = stream }, [stream])

  const [ws, setWs] = useWorkspaceState(room)
  const scratch = useScratch({ room, sid, token, canSave: true })

  // Current station: poll + live push from the interviewer.
  useEffect(() => {
    if (!phase3 || ended) return
    const load = () => api.get(`/room/${sid}/segments`).then((r) => setSegment((s) => (s?.id === r.current?.id ? s : r.current))).catch(() => {})
    load()
    const id = setInterval(load, 3000)
    return () => clearInterval(id)
  }, [api, sid, phase3, ended])
  useData(room, 'ui', (m) => {
    if (m.type === 'station') setSegment(m.segment)
    if (m.type === 'ended') setEnded(true)
  })
  // The call ends when the session leaves in_progress.
  useEffect(() => {
    if (ended) return
    const id = setInterval(() => api.get(`/c/${sid}`).then((r) => r.status !== 'in_progress' && setEnded(true)).catch(() => {}), 5000)
    return () => clearInterval(id)
  }, [api, sid, ended])
  useEffect(() => { if (ended) { const timer = setTimeout(onDone, 4000); return () => clearTimeout(timer) } }, [ended, onDone])

  const coding = segment?.kind === 'coding'
  useEffect(() => { if (coding) setTab('problem') }, [segment?.id, coding])
  useEffect(() => { if (ws.open) setTab('workspace') }, [ws.open, ws.tool])

  if (ended) return <StatusPage title={t('candidate.call.endedTitle')}>{t('candidate.call.endedBody')}</StatusPage>
  if (state === 'error') {
    return <StatusPage tone="danger" icon="!" title={t('candidate.call.joinFailed')} actions={<Button onClick={() => location.reload()}>{t('common.tryAgain')}</Button>}>{error}</StatusPage>
  }

  const both = coding && ws.open
  const showProblem = coding && (!both || tab === 'problem')
  const showWs = ws.open && (!both || tab === 'workspace')

  return (
    <div className="app">
      <CandidateBar title={`${t(phase3 ? 'phase.interview' : 'phase.screening')} · ${info.candidate_name}`}>
        {recState === 'recording' && <span className="rec"><i className="dot" />REC</span>}
        {proctored && <Pill tone="dim">{t('candidate.proctored')}</Pill>}
        {segment && <Pill tone={coding ? 'ai' : 'human'}>{coding ? t('candidate.call.coding') : t('candidate.call.qa')}</Pill>}
      </CandidateBar>
      <main className="call-page">
        <CallStage room={room} layout="candidate" compact={coding || ws.open} />
        <CallControls room={room} state={state}>
          <span className="spacer" />
          {connected && <WorkspaceButton ws={ws} setWs={setWs} />}
        </CallControls>
        {error && state !== 'error' && <div className="alert warn"><span>{error}</span></div>}
        {both && <Segmented value={tab} onChange={setTab} options={[['problem', t('candidate.call.tabProblem')], ['workspace', t('candidate.call.tabWorkspace')]]} />}
        {showProblem && (
          <div className="work-split">
            <section className="card statement">
              {segment.problem ? <>
                <div className="caps mb-8">{t('candidate.call.problem')}</div>
                <h2 className="mb-16">{segment.problem.title}</h2>
                <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{segment.problem.statement || ''}</ReactMarkdown></div>
              </> : <p className="muted">{t('candidate.call.noBankProblem')}</p>}
            </section>
            <Notepad room={room} sid={sid} token={token} segment={segment} seed={false} canEdit canSave={false} height="calc(100vh - 420px)" />
          </div>
        )}
        {showWs && <Workspace room={room} scratch={scratch} ws={ws} setWs={setWs} canEdit height={coding ? 'calc(100vh - 460px)' : 'calc(100vh - 420px)'} />}
        {!coding && !ws.open && connected && <p className="small muted-2 center">{t('candidate.call.hint')}</p>}
      </main>
      <video ref={vref} autoPlay muted playsInline className="probe-video" aria-hidden="true" />
    </div>
  )
}
