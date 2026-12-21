import { lazy, Suspense, useEffect, useLayoutEffect, useRef } from 'react'
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { hrToken } from './lib/api.js'
import { Icon, Logo, Spinner } from './components/ui.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'
import { LangToggle, useT } from './i18n/I18nProvider.jsx'
import Login from './hr/Login.jsx'

const Dashboard = lazy(() => import('./hr/Dashboard.jsx'))
const CaseList = lazy(() => import('./hr/CaseList.jsx'))
const CaseSetup = lazy(() => import('./hr/CaseSetup.jsx'))
const FinalReport = lazy(() => import('./hr/FinalReport.jsx'))
const Bank = lazy(() => import('./hr/Bank.jsx'))
const Account = lazy(() => import('./hr/Account.jsx'))
const Ranking = lazy(() => import('./hr/Ranking.jsx'))
const CandidateEntry = lazy(() => import('./candidate/CandidateEntry.jsx'))
const RescheduleRequest = lazy(() => import('./candidate/RescheduleRequest.jsx'))
const InterviewerJoin = lazy(() => import('./interviewer/InterviewerJoin.jsx'))

// Mailpit's web inbox (the fake SMTP server of docker-compose.yml) exists only on a developer's machine. A deployed
// site sends real mail, so the link is shown on localhost only and points at the same host the app was opened on.
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const MAIL_INBOX_URL = LOCAL_HOSTS.has(window.location.hostname)
  ? `${window.location.protocol}//${window.location.hostname}:8025`
  : null

function AccountMenu({ onSignOut }) {
  const { t } = useT()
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
      <summary className="btn ghost sm"><Icon name="user" size={14} />{t('nav.account')}<Icon name="chevronDown" size={12} /></summary>
      <div className="menu-pop">
        <Link to="/account"><Icon name="user" size={14} />{t('nav.accountSettings')}</Link>
        <button type="button" onClick={onSignOut}><Icon name="logout" size={14} />{t('nav.signOut')}</button>
      </div>
    </details>
  )
}

function HrShell() {
  const nav = useNavigate()
  const { t } = useT()
  if (!hrToken.get()) return <Navigate to="/login" replace />
  return (
    <div className="app hr">
      <aside className="sidebar">
        <Logo to="/dashboard" label={t('nav.home')} />
        <nav className="side-nav" aria-label={t('nav.main')}>
          <NavLink to="/dashboard"><Icon name="grid" size={16} />{t('nav.overview')}</NavLink>
          <NavLink to="/interviews"><Icon name="users" size={16} />{t('nav.candidates')}</NavLink>
          <NavLink to="/bank"><Icon name="book" size={16} />{t('nav.bank')}</NavLink>
        </nav>
        <div className="side-foot">
          {MAIL_INBOX_URL && (
            <a className="side-link" href={MAIL_INBOX_URL} target="_blank" rel="noreferrer"><Icon name="mail" size={14} />{t('nav.mailInbox')}</a>
          )}
          <div className="row gap-4">
            <AccountMenu onSignOut={() => { hrToken.set(null); nav('/login') }} />
            <LangToggle />
          </div>
        </div>
      </aside>
      <main className="main">
        <ErrorBoundary><Suspense fallback={<div className="page center"><Spinner /></div>}><Outlet /></Suspense></ErrorBoundary>
      </main>
    </div>
  )
}

// Candidate and interviewer pages keep the dark palette (video rooms): html.theme-dark while one of them is open.
function DarkTheme() {
  useLayoutEffect(() => {
    document.documentElement.classList.add('theme-dark')
    return () => document.documentElement.classList.remove('theme-dark')
  }, [])
  return <Outlet />
}

export default function App() {
  return (
    <ErrorBoundary>
    <Suspense fallback={<div className="full-center"><Spinner /></div>}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<HrShell />}>
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/ranking" element={<Ranking />} />
          <Route path="/interviews" element={<CaseList />} />
          <Route path="/interviews/new" element={<CaseSetup />} />
          <Route path="/interviews/:id" element={<CaseSetup />} />
          <Route path="/interviews/:id/report" element={<FinalReport />} />
          <Route path="/bank" element={<Bank />} />
          <Route path="/account" element={<Account />} />
        </Route>
        <Route element={<DarkTheme />}>
          <Route path="/interview/:sid" element={<CandidateEntry />} />
          <Route path="/interview/:sid/reschedule" element={<RescheduleRequest />} />
          <Route path="/join/:sid" element={<InterviewerJoin />} />
        </Route>
        <Route path="*" element={<Navigate to="/dashboard" replace />} />
      </Routes>
    </Suspense>
    </ErrorBoundary>
  )
}
