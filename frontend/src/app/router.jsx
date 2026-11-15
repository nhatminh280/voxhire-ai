import { createBrowserRouter, Navigate } from 'react-router-dom'
import WithId from './WithId.jsx'
import App from '../App.jsx'
import InterviewRoom from '../pages/InterviewRoom.jsx'
import CandidateProfile from '../pages/CandidateProfile.jsx'
import PlanReview from '../pages/PlanReview.jsx'
import ObserveRoom from '../pages/ObserveRoom.jsx'
import CasePage from '../hr/CasePage.jsx'
import SessionSetup from '../hr/SessionSetup.jsx'

// Routes (SOW-10 §3.1, F1). The HR app shell owns /, /interviews and
// /interviews/new; every other page is full-screen.
//   /plan/:id        HR plan review (draft → refine → approve → link)
//   /interview/:id   candidate live room (an interview id or a session id)
//   /observe/:id     HR live observer room
//   /candidate/:id   HR candidate dossier
//   /interviews/:id  HR case page: the pipeline of sessions (F3.3)
//   /sessions/:id/setup  HR session setup: phases + bank items (F3.4)
export const router = createBrowserRouter([
  { path: '/', element: <App /> },
  { path: '/interviews', element: <App /> },
  { path: '/interviews/new', element: <App /> },
  { path: '/tickets', element: <App /> },  // HR ticket inbox (SOW-05)
  { path: '/interviews/:id', element: <CasePage /> },
  { path: '/sessions/:id/setup', element: <SessionSetup /> },
  { path: '/plan/:id', element: <WithId page={PlanReview} prop="interviewId" /> },
  { path: '/interview/:id', element: <WithId page={InterviewRoom} prop="interviewId" /> },
  { path: '/observe/:id', element: <WithId page={ObserveRoom} prop="interviewId" /> },
  { path: '/candidate/:id', element: <WithId page={CandidateProfile} prop="candidateId" /> },
  { path: '*', element: <Navigate to="/" replace /> },
])
