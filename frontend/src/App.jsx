import { lazy, Suspense } from 'react'
import { Navigate, NavLink, Outlet, Route, Routes, useNavigate } from 'react-router-dom'
import { hrToken } from './lib/api.js'
import { Logo, Spinner } from './components/ui.jsx'
import Login from './hr/Login.jsx'

const CaseList = lazy(() => import('./hr/CaseList.jsx'))
const CaseSetup = lazy(() => import('./hr/CaseSetup.jsx'))
const FinalReport = lazy(() => import('./hr/FinalReport.jsx'))
const Bank = lazy(() => import('./hr/Bank.jsx'))
const Account = lazy(() => import('./hr/Account.jsx'))
const CandidateEntry = lazy(() => import('./candidate/CandidateEntry.jsx'))
const RescheduleRequest = lazy(() => import('./candidate/RescheduleRequest.jsx'))
const InterviewerJoin = lazy(() => import('./interviewer/InterviewerJoin.jsx'))

function HrShell() {
  const nav = useNavigate()
  if (!hrToken.get()) return <Navigate to="/login" replace />
  return (
    <div className="app">
      <header className="topbar">
        <Logo />
        <nav className="nav">
          <NavLink to="/interviews" end>Candidates</NavLink>
          <NavLink to="/interviews/new">New</NavLink>
          <NavLink to="/bank">Bank</NavLink>
        </nav>
        <div className="spacer" />
        <a className="label-mono-sm muted" href="http://localhost:8025" target="_blank" rel="noreferrer">mail inbox ↗</a>
        <NavLink className="btn ghost sm" to="/account">Account</NavLink>
        <button className="btn ghost sm" onClick={() => { hrToken.set(null); nav('/login') }}>Sign out</button>
      </header>
      <Suspense fallback={<div className="page center"><Spinner /></div>}><Outlet /></Suspense>
    </div>
  )
}

export default function App() {
  return (
    <Suspense fallback={<div className="full-center"><Spinner /></div>}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<HrShell />}>
          <Route path="/interviews" element={<CaseList />} />
          <Route path="/interviews/new" element={<CaseSetup />} />
          <Route path="/interviews/:id" element={<CaseSetup />} />
          <Route path="/interviews/:id/report" element={<FinalReport />} />
          <Route path="/bank" element={<Bank />} />
          <Route path="/account" element={<Account />} />
        </Route>
        <Route path="/interview/:sid" element={<CandidateEntry />} />
        <Route path="/interview/:sid/reschedule" element={<RescheduleRequest />} />
        <Route path="/join/:sid" element={<InterviewerJoin />} />
        <Route path="*" element={<Navigate to="/interviews" replace />} />
      </Routes>
    </Suspense>
  )
}
