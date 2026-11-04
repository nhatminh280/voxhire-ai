import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.jsx'
import InterviewRoom from './pages/InterviewRoom.jsx'
import CandidateProfile from './pages/CandidateProfile.jsx'
import PlanReview from './pages/PlanReview.jsx'
import ObserveRoom from './pages/ObserveRoom.jsx'

// Path-based routing (no router lib):
//   /plan/:id        → HR plan review (draft → refine → approve → link)
//   /interview/:id   → candidate live interview room
//   /observe/:id     → HR live observer room (P12: watch + control)
//   /candidate/:id   → HR candidate dossier
//   everything else  → the HR app shell
const path = window.location.pathname
const planMatch = path.match(/^\/plan\/([^/]+)/)
const interviewMatch = path.match(/^\/interview\/([^/]+)/)
const observeMatch = path.match(/^\/observe\/([^/]+)/)
const candidateMatch = path.match(/^\/candidate\/([^/]+)/)

const screen = planMatch
  ? <PlanReview interviewId={planMatch[1]} />
  : interviewMatch
    ? <InterviewRoom interviewId={interviewMatch[1]} />
    : observeMatch
      ? <ObserveRoom interviewId={observeMatch[1]} />
      : candidateMatch
        ? <CandidateProfile candidateId={candidateMatch[1]} />
        : <App />

createRoot(document.getElementById('root')).render(
  <StrictMode>
    {screen}
  </StrictMode>,
)
