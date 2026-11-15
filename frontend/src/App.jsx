import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import './App.css'
import { Icon } from './components/icons.jsx'
import Home from './pages/Home.jsx'
import Interview from './pages/Interview.jsx'
import Result from './pages/Result.jsx'
import TicketInbox from './hr/TicketInbox.jsx'
import LoginPage from './pages/LoginPage.jsx'
import RegisterPage from './pages/RegisterPage.jsx'
import { loadInterviews } from './utils/interviews.js'
import { fetchMe, logout } from './utils/auth.js'
import { POLL_MS, TAB_PATHS, TABS } from './constants/app.js'

const PROTECTED = new Set(['interview', 'result'])

// Shared nav right — changes based on auth state. Module-scope so React sees
// a stable component type and reconciles the header in place instead of
// remounting it on every App render.
function NavRight({
  user,
  dropdownOpen,
  setDropdownOpen,
  dropdownRef,
  setAuthView,
  setPendingTab,
  onLogout,
}) {
  if (user === null) {
    // Still checking token — render nothing to avoid flicker
    return <div className="nav__right" />
  }

  if (!user) {
    return (
      <div className="nav__right">
        <button
          className="btn btn--ghost btn--sm"
          onClick={() => { setPendingTab(null); setAuthView('login') }}
        >
          Sign in
        </button>
        <button
          className="btn btn--primary btn--sm"
          onClick={() => { setPendingTab(null); setAuthView('register') }}
        >
          Register
        </button>
      </div>
    )
  }

  const initial = user.username?.[0]?.toUpperCase() ?? '?'
  return (
    <div className="nav__right" ref={dropdownRef}>
      <button
        className="user-avatar-btn"
        onClick={() => setDropdownOpen((v) => !v)}
        aria-expanded={dropdownOpen}
      >
        <div className="user-avatar">{initial}</div>
        <span className="user-avatar__name">{user.username}</span>
        <Icon name="chevron" size={14} style={{ transform: dropdownOpen ? 'rotate(180deg)' : 'rotate(0deg)', transition: 'transform 0.18s' }} />
      </button>

      {dropdownOpen && (
        <div className="user-dropdown">
          <div className="user-dropdown__info">
            <div className="user-dropdown__avatar">{initial}</div>
            <div>
              <div className="user-dropdown__name">{user.username}</div>
              <div className="user-dropdown__email">{user.email}</div>
            </div>
          </div>
          <div className="user-dropdown__divider" />
          <button className="user-dropdown__item user-dropdown__item--danger" onClick={onLogout}>
            <Icon name="logout" size={15} />
            Sign out
          </button>
        </div>
      )}
    </div>
  )
}

// Shared tabs nav — module-scope for the same reason.
function NavTabs({ activeTab, authView, setAuthView, setPendingTab, setTab, onSelectTab }) {
  return (
    <nav className="tabs">
      {TABS.map((t) => (
        <button
          key={t.id}
          className={`tab${activeTab === t.id && !authView ? ' is-active' : ''}`}
          onClick={() => {
            if (!PROTECTED.has(t.id)) {
              setAuthView(null)
              setPendingTab(null)
              setTab(t.id)
            } else {
              onSelectTab(t.id)
            }
          }}
        >
          {t.label}
        </button>
      ))}
    </nav>
  )
}

export default function App() {
  // The active tab is the URL (SOW-10 F1); `/?tab=result` links keep working.
  const location = useLocation()
  const navigate = useNavigate()
  const legacyTab = new URLSearchParams(location.search).get('tab')
  const tab = (location.pathname === '/' && legacyTab in TAB_PATHS)
    ? legacyTab
    : (Object.keys(TAB_PATHS).find((id) => TAB_PATHS[id] === location.pathname) ?? 'home')
  const setTab = useCallback((id) => navigate(TAB_PATHS[id] ?? '/'), [navigate])
  const [interviews, setInterviews] = useState([])
  const [loadError, setLoadError] = useState(null)
  const [loading, setLoading] = useState(false)
  const inFlight = useRef(false)

  // null = checking token, false = guest, object = logged-in user
  const [user, setUser] = useState(null)
  // 'login' | 'register' | null
  const [authView, setAuthView] = useState(null)
  const [pendingTab, setPendingTab] = useState(null)
  // Email carried over from a failed login so Register pre-fills it.
  const [prefillEmail, setPrefillEmail] = useState('')

  // Avatar dropdown
  const [dropdownOpen, setDropdownOpen] = useState(false)
  const dropdownRef = useRef(null)

  // Restore session on mount
  useEffect(() => {
    fetchMe().then((u) => setUser(u ?? false))
  }, [])

  // Close dropdown when clicking outside
  useEffect(() => {
    function onOutsideClick(e) {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target)) {
        setDropdownOpen(false)
      }
    }
    document.addEventListener('mousedown', onOutsideClick)
    return () => document.removeEventListener('mousedown', onOutsideClick)
  }, [])

  const refresh = useCallback(async () => {
    if (inFlight.current) return
    inFlight.current = true
    setLoading(true)
    try {
      const list = await loadInterviews()
      setInterviews(list)
      setLoadError(null)
    } catch (err) {
      setLoadError(err.message)
    } finally {
      setLoading(false)
      inFlight.current = false
    }
  }, [])

  const selectTab = useCallback(
    (id) => {
      if (PROTECTED.has(id) && !user) {
        setPendingTab(id)
        setAuthView('login')
        return
      }
      setAuthView(null)
      setPendingTab(null)
      setTab(id)
      if (id === 'result') refresh()
    },
    [user, refresh, setTab],
  )

  async function handleAuthSuccess() {
    const u = await fetchMe()
    setUser(u ?? false)
    setAuthView(null)
    const dest = pendingTab ?? 'interview'
    setPendingTab(null)
    setTab(dest)
    if (dest === 'result') refresh()
  }

  function handleLogout() {
    logout()
    setUser(false)
    setDropdownOpen(false)
    setTab('home')
    setAuthView(null)
    setPendingTab(null)
  }

  // Poll for fresh state while Result tab is open
  useEffect(() => {
    if (tab !== 'result') return
    const id = setInterval(refresh, POLL_MS)
    return () => clearInterval(id)
  }, [tab, refresh])

  // Refetch on browser focus
  useEffect(() => {
    function onVisible() {
      if (document.visibilityState === 'visible' && tab === 'result') refresh()
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onVisible)
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onVisible)
    }
  }, [tab, refresh])

  function goHomeStart(target = 'interview') {
    selectTab(target)
  }

  // Auth view (login/register) — no navigation pane, same background tone
  if (authView) {
    return (
      <div className="app auth-app">
        <main className="app__main auth-app__main">
          <button
            className="auth-back-btn"
            onClick={() => { setAuthView(null); setPendingTab(null) }}
          >
            <Icon name="arrow" size={14} style={{ transform: 'rotate(180deg)' }} />
            Back to home
          </button>

          {authView === 'register' ? (
            <RegisterPage
              onRegister={handleAuthSuccess}
              onGoLogin={() => setAuthView('login')}
              initialEmail={prefillEmail}
            />
          ) : (
            <LoginPage
              onLogin={handleAuthSuccess}
              onGoRegister={(email) => { setPrefillEmail(email || ''); setAuthView('register') }}
            />
          )}
        </main>

        <footer className="footer">
          <div className="container" style={{ display: 'flex', justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: 8 }}>
            <span>© 2026 VoxHire — internal HR tool.</span>
            <span>Powered by a 4-agent AI interview panel</span>
          </div>
        </footer>
      </div>
    )
  }

  return (
    <div className="app">
      <header className="nav">
        <div className="container nav__inner">
          <div className="brand">
            <div className="brand__mark"><Icon name="mic" size={21} /></div>
            <div>
              <div className="brand__name">VoxHire</div>
              <div className="brand__sub">AI voice interview platform</div>
            </div>
          </div>

          <NavTabs
            activeTab={tab}
            authView={authView}
            setAuthView={setAuthView}
            setPendingTab={setPendingTab}
            setTab={setTab}
            onSelectTab={selectTab}
          />
          <NavRight
            user={user}
            dropdownOpen={dropdownOpen}
            setDropdownOpen={setDropdownOpen}
            dropdownRef={dropdownRef}
            setAuthView={setAuthView}
            setPendingTab={setPendingTab}
            onLogout={handleLogout}
          />
        </div>
      </header>

      <main className="app__main">
        {tab === 'home' && <Home onStart={goHomeStart} />}
        {tab === 'interview' && <Interview />}
        {tab === 'result' && (
          <Result
            interviews={interviews}
            loadError={loadError}
            loading={loading}
            onNew={() => selectTab('interview')}
            onRefresh={refresh}
          />
        )}
        {tab === 'tickets' && <TicketInbox />}
      </main>

      <footer className="footer">
        <div className="container" style={{ display: 'flex', justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: 8 }}>
          <span>© 2026 VoxHire — internal HR tool.</span>
          <span>Powered by a 4-agent AI interview panel</span>
        </div>
      </footer>
    </div>
  )
}
