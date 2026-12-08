import { lazy, Suspense } from 'react'
import { Navigate, NavLink, Outlet, Route, Routes, useNavigate } from 'react-router-dom'
import { hrToken } from './lib/api.js'
import { Logo, Spinner } from './components/ui.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'
import { LangToggle, useT } from './i18n/I18nProvider.jsx'
import Login from './hr/Login.jsx'

const CaseList = lazy(() => import('./hr/CaseList.jsx'))
const CaseSetup = lazy(() => import('./hr/CaseSetup.jsx'))
const FinalReport = lazy(() => import('./hr/FinalReport.jsx'))
const Bank = lazy(() => import('./hr/Bank.jsx'))
const Account = lazy(() => import('./hr/Account.jsx'))
const CandidateEntry = lazy(() => import('./candidate/CandidateEntry.jsx'))
const RescheduleRequest = lazy(() => import('./candidate/RescheduleRequest.jsx'))
const InterviewerJoin = lazy(() => import('./interviewer/InterviewerJoin.jsx'))

// Mailpit's web inbox (the fake SMTP server of docker-compose.yml) exists only on a developer's machine. A deployed
// site sends real mail, so the link is shown on localhost only and points at the same host the app was opened on.
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const MAIL_INBOX_URL = LOCAL_HOSTS.has(window.location.hostname)
  ? `${window.location.protocol}//${window.location.hostname}:8025`
  : null

function HrShell() {
  const nav = useNavigate()
  const { t } = useT()
  if (!hrToken.get()) return <Navigate to="/login" replace />
  return (
    <div className="app">
      <header className="topbar">
        <Logo />
        <nav className="nav">
          <NavLink to="/interviews" end>{t('nav.candidates')}</NavLink>
          <NavLink to="/interviews/new">{t('nav.new')}</NavLink>
          <NavLink to="/bank">{t('nav.bank')}</NavLink>
        </nav>
        <div className="spacer" />
        {MAIL_INBOX_URL && (
          <a className="label-mono-sm muted" href={MAIL_INBOX_URL} target="_blank" rel="noreferrer">{t('nav.mailInbox')}</a>
        )}
        <LangToggle />
        <NavLink className="btn ghost sm" to="/account">{t('nav.account')}</NavLink>
        <button className="btn ghost sm" onClick={() => { hrToken.set(null); nav('/login') }}>{t('nav.signOut')}</button>
      </header>
      <ErrorBoundary><Suspense fallback={<div className="page center"><Spinner /></div>}><Outlet /></Suspense></ErrorBoundary>
    </div>
  )
}

export default function App() {
  return (
    <ErrorBoundary>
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
    </ErrorBoundary>
  )
}
