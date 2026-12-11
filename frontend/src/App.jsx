import { lazy, Suspense, useEffect, useRef } from 'react'
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { hrToken } from './lib/api.js'
import { Icon, Logo, Spinner } from './components/ui.jsx'
import Login from './hr/Login.jsx'

const CaseList = lazy(() => import('./hr/CaseList.jsx'))
const CaseSetup = lazy(() => import('./hr/CaseSetup.jsx'))
const FinalReport = lazy(() => import('./hr/FinalReport.jsx'))
const Bank = lazy(() => import('./hr/Bank.jsx'))
const Account = lazy(() => import('./hr/Account.jsx'))
const CandidateEntry = lazy(() => import('./candidate/CandidateEntry.jsx'))
const RescheduleRequest = lazy(() => import('./candidate/RescheduleRequest.jsx'))
const InterviewerJoin = lazy(() => import('./interviewer/InterviewerJoin.jsx'))

function AccountMenu({ onSignOut }) {
  const ref = useRef(null)
  const loc = useLocation()
  useEffect(() => { if (ref.current) ref.current.open = false }, [loc.pathname]) // close after navigating
  useEffect(() => { // close on outside click
    const k = (e) => { if (ref.current?.open && !ref.current.contains(e.target)) ref.current.open = false }
    document.addEventListener('mousedown', k)
    return () => document.removeEventListener('mousedown', k)
  }, [])
  return (
    <details className="menu" ref={ref}>
      <summary className="btn ghost sm"><Icon name="user" size={14} />Account<Icon name="chevronDown" size={12} /></summary>
      <div className="menu-pop">
        <Link to="/account"><Icon name="user" size={14} />Account settings</Link>
        <button type="button" onClick={onSignOut}><Icon name="logout" size={14} />Sign out</button>
      </div>
    </details>
  )
}

function HrShell() {
  const nav = useNavigate()
  if (!hrToken.get()) return <Navigate to="/login" replace />
  return (
    <div className="app">
      <header className="topbar">
        <Logo />
        <nav className="nav">
          <NavLink to="/interviews">Candidates</NavLink>
          <NavLink to="/bank">Bank</NavLink>
        </nav>
        <div className="spacer" />
        {import.meta.env.DEV && <a className="label-mono-sm muted" href="http://localhost:8025" target="_blank" rel="noreferrer">mail inbox <Icon name="external" size={12} /></a>}
        <AccountMenu onSignOut={() => { hrToken.set(null); nav('/login') }} />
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
