import { Spinner } from '@/components/icons.jsx'

// "Submit test?" — the last step; answers cannot change afterwards.
export default function OASubmitDialog({ warning, busy, error, onConfirm, onCancel }) {
  return (
    <div role="dialog" aria-modal="true" aria-labelledby="oa-submit-title" style={{ position: 'fixed', inset: 0,
      zIndex: 80, display: 'grid', placeItems: 'center', padding: 16, background: 'rgba(8,10,16,0.72)' }}>
      <div className="card" style={{ width: '100%', maxWidth: 440, padding: 24, display: 'flex',
        flexDirection: 'column', gap: 14 }}>
        <h2 id="oa-submit-title" style={{ margin: 0, fontSize: 18, color: 'var(--color-text)' }}>Submit your test?</h2>
        <p style={{ margin: 0, fontSize: 14, lineHeight: 1.6, color: 'var(--ink-2)' }}>
          You cannot change your answers or code after submitting.
        </p>
        {warning && <p style={{ margin: 0, fontSize: 14, color: '#fbbf24' }}>{warning}</p>}
        {error && <p role="alert" style={{ margin: 0, fontSize: 13, color: '#ff6b6b' }}>{error}</p>}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
          <button type="button" className="btn btn--ghost btn--sm" onClick={onCancel} disabled={busy}>
            Keep working
          </button>
          <button type="button" className="btn btn--primary btn--sm" onClick={onConfirm} disabled={busy}>
            {busy && <Spinner size={14} />}
            Submit test
          </button>
        </div>
      </div>
    </div>
  )
}
