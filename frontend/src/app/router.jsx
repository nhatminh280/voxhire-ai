import { createBrowserRouter, Navigate } from 'react-router-dom'
import WithId from './WithId.jsx'
import App from '../App.jsx'
import CandidateEntry from '../pages/CandidateEntry.jsx'
import CandidateProfile from '../pages/CandidateProfile.jsx'
import PlanReview from '../pages/PlanReview.jsx'
import ObserveRoom from '../pages/ObserveRoom.jsx'
import InterviewerJoin from '../pages/InterviewerJoin.jsx'
import CaseSetup from '../hr/CaseSetup.jsx'
import FinalReport from '../hr/FinalReport.jsx'
import SessionSetup from '../hr/SessionSetup.jsx'

// Routes (SOW-10 §3.1, F1; SOW-13 §6). The HR app shell owns /, /interviews
// and /interviews/new; every other page is full-screen.
//   /interviews/:id         HR case setup: candidate + Phase 1 → 2 → 3 (SOW-13)
//   /interviews/:id/report  HR final report over the three phases (SOW-13 B10)
//   /interview/:id          candidate link: OA test / call / AI room by session
//   /join/:id               interviewer link: name → interviewer room (SOW-13 B3)
//   /plan/:id               HR plan review (old single-session flow)
//   /observe/:id            HR live observer room
//   /candidate/:id          HR candidate dossier
//   /sessions/:id/setup     HR session setup: phases + bank items (F3.4)
export const router = createBrowserRouter([
  { path: '/', element: <App /> },
  { path: '/interviews', element: <App /> },
  { path: '/interviews/new', element: <App /> },
  { path: '/tickets', element: <App /> },  // HR ticket inbox (SOW-05)
  { path: '/interviews/:id', element: <CaseSetup /> },
  { path: '/interviews/:id/report', element: <FinalReport /> },
  { path: '/sessions/:id/setup', element: <SessionSetup /> },
  { path: '/plan/:id', element: <WithId page={PlanReview} prop="interviewId" /> },
  { path: '/interview/:id', element: <WithId page={CandidateEntry} prop="interviewId" /> },
  { path: '/join/:id', element: <WithId page={InterviewerJoin} prop="sessionId" /> },
  { path: '/observe/:id', element: <WithId page={ObserveRoom} prop="interviewId" /> },
  { path: '/candidate/:id', element: <WithId page={CandidateProfile} prop="candidateId" /> },
  { path: '*', element: <Navigate to="/" replace /> },
])
