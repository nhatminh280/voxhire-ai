// App shell: top navigation tabs and live-refresh cadence.

// Each HR tab has its own URL (SOW-10 F1); `?tab=<id>` on / still works.
export const TAB_PATHS = { home: '/', interview: '/interviews/new', result: '/interviews', tickets: '/tickets' }

export const TABS = [
  { id: 'home', label: 'Home', icon: 'home' },
  { id: 'interview', label: 'Interview', icon: 'video' },
  { id: 'result', label: 'Result', icon: 'table' },
  { id: 'tickets', label: 'Tickets', icon: 'inbox' },  // SOW-05: candidates' problem reports
]

// Auto-refresh the interview list every 20s while the Result tab is open, so
// status changes (in_progress → completed, new reports) appear without F5.
export const POLL_MS = 20000
