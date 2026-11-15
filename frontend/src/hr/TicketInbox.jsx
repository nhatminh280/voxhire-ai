import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { listTicketInbox, updateTicket } from '@/api/tickets.js'
import { categoryLabel } from '@/utils/tickets.js'

// HR's tickets (SOW-05, task 5.4): every unresolved report from my cases,
// refreshed every few seconds. Resolving a blocking one resumes its session.
const REFRESH_MS = 5000
const ROUND = { oa: 'OA', screening: 'Screening', technical: 'Technical' }

export default function TicketInbox() {
  const [tickets, setTickets] = useState([])
  const [error, setError] = useState('')
  const [notes, setNotes] = useState({})
  const [busy, setBusy] = useState(null)

  const [round, setRound] = useState(0)  // bumped to load again
  const reload = useCallback(() => setRound((n) => n + 1), [])

  useEffect(() => {
    let alive = true
    listTicketInbox('unresolved')
      .then((rows) => {
        if (!alive) return
        setTickets(rows)
        setError('')
      })
      .catch((e) => { if (alive) setError(e.message) })
    return () => { alive = false }
  }, [round])

  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') reload()
    }, REFRESH_MS)
    return () => clearInterval(id)
  }, [reload])

  async function act(ticket, status) {
    setBusy(ticket.id)
    try {
      await updateTicket(ticket.id, { status, note: notes[ticket.id] || null, action: 'none' })
      reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <section className="container" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <h2 style={{ margin: 0 }}>Tickets <span style={{ fontSize: 14, color: 'var(--color-muted)' }}>({tickets.length} open)</span></h2>
      {error && <p style={{ color: '#ff6b6b', margin: 0 }}>{error}</p>}
      {tickets.length === 0 && !error && <p style={{ color: 'var(--color-muted)' }}>No open tickets.</p>}
      {tickets.map((t) => (
        <article key={t.id} className="card" style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'baseline' }}>
            <strong>{categoryLabel(t.category, 'en')}</strong>
            {t.blocking && <span style={{ color: '#fbbf24', fontSize: 12 }}>blocking — session paused</span>}
            <span style={{ fontSize: 12, color: 'var(--color-muted)' }}>
              {t.raised_by} · {ROUND[t.session_type] || t.session_type} · {new Date(t.created_at).toLocaleString()}
            </span>
            <span style={{ fontSize: 12 }}>{t.status}</span>
          </div>
          <Link to={`/interviews/${t.interview_id}`}>{t.candidate_name || 'Candidate'}</Link>
          {t.message && <p style={{ margin: 0 }}>{t.message}</p>}
          {t.diagnostics && (
            <details>
              <summary style={{ cursor: 'pointer', fontSize: 12 }}>Diagnostics</summary>
              <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>{JSON.stringify(t.diagnostics, null, 2)}</pre>
            </details>
          )}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <input
              placeholder="Note (optional)"
              value={notes[t.id] || ''}
              maxLength={1000}
              onChange={(e) => setNotes((n) => ({ ...n, [t.id]: e.target.value }))}
              style={{ flex: '1 1 220px' }}
            />
            {t.status === 'open' && (
              <button className="btn btn--ghost" disabled={busy === t.id} onClick={() => act(t, 'acknowledged')}>
                Acknowledge
              </button>
            )}
            <button className="btn btn--primary" disabled={busy === t.id} onClick={() => act(t, 'resolved')}>
              Resolve
            </button>
          </div>
        </article>
      ))}
    </section>
  )
}
