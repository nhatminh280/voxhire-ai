import { useState } from 'react'
import { raiseTicket } from '@/api/tickets.js'
import { TICKET_CATEGORIES, categoryLabel, isBlocking, ticketText } from '@/utils/tickets.js'

// The candidate's "Báo lỗi" (SOW-05, task 5.4): category chips + a short
// note; the page attaches device / call state. A blocking problem pauses an
// AI-led session; the pause screen offers "Continue".
export default function TicketButton({ interviewId, language, diagnostics }) {
  const t = ticketText(language)
  const [open, setOpen] = useState(false)
  const [category, setCategory] = useState(null)
  const [message, setMessage] = useState('')
  const [sending, setSending] = useState(false)
  const [notice, setNotice] = useState(null)

  async function send() {
    if (!category || sending) return
    setSending(true)
    try {
      await raiseTicket(interviewId, { category, message, diagnostics: diagnostics?.() ?? null })
      setNotice(isBlocking(category) ? t.sentBlocking : t.sent)
      setOpen(false)
      setCategory(null)
      setMessage('')
    } catch (e) {
      setNotice(e?.status === 429 ? t.limit : t.failed)
    } finally {
      setSending(false)
    }
  }

  return (
    <>
      <button
        type="button"
        className="btn btn--ghost"
        onClick={() => { setOpen(true); setNotice(null) }}
        style={{ position: 'fixed', left: 16, bottom: 16, zIndex: 45 }}
      >
        🎫 {t.button}
      </button>
      {notice && (
        <div role="status" style={{ position: 'fixed', left: 16, bottom: 64, zIndex: 45, maxWidth: 320,
          fontSize: 13, background: 'var(--color-surface, #151922)', borderRadius: 10, padding: '10px 12px' }}>
          {notice}
        </div>
      )}
      {open && (
        <div role="dialog" aria-modal="true" style={{ position: 'fixed', inset: 0, zIndex: 70,
          background: 'rgba(8,10,16,0.7)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
          <div style={{ width: '100%', maxWidth: 440, background: 'var(--color-surface, #151922)',
            borderRadius: 14, padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
            <p style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>{t.title}</p>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {TICKET_CATEGORIES.map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`btn ${category === c ? 'btn--primary' : 'btn--ghost'}`}
                  onClick={() => setCategory(c)}
                  aria-pressed={category === c}
                >
                  {categoryLabel(c, language)}
                </button>
              ))}
            </div>
            <textarea
              value={message}
              maxLength={1000}
              rows={3}
              placeholder={t.placeholder}
              onChange={(e) => setMessage(e.target.value)}
              style={{ width: '100%', resize: 'vertical' }}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn--ghost" onClick={() => setOpen(false)}>{t.cancel}</button>
              <button type="button" className="btn btn--primary" disabled={!category || sending} onClick={send}>
                {t.send}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
