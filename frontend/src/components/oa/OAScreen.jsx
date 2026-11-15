import { Icon } from '@/components/icons.jsx'

const TONES = {
  ok: 'var(--color-accent)',
  warn: '#fbbf24',
  error: '#ff6b6b',
}

// A full-page centred message of the OA test page: thank-you, closed test,
// another tab, the resume gate, errors.
export default function OAScreen({ icon = 'shield', tone = 'ok', title, children, actions, wide = false }) {
  const color = TONES[tone] ?? TONES.ok
  return (
    <div style={{ minHeight: '100vh', display: 'grid', placeItems: 'center', padding: 24,
      background: 'var(--color-bg)' }}>
      <div className="card" style={{ width: '100%', maxWidth: wide ? 640 : 480, padding: 28,
        display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 14, textAlign: 'center' }}>
        <div aria-hidden="true" style={{ width: 56, height: 56, borderRadius: '50%', display: 'grid',
          placeItems: 'center', color, border: `2px solid ${color}` }}>
          <Icon name={icon} size={24} />
        </div>
        <h1 style={{ margin: 0, fontSize: 20, color: 'var(--color-text)' }}>{title}</h1>
        {children && (
          <div style={{ fontSize: 14, lineHeight: 1.65, color: 'var(--ink-2)', width: '100%' }}>{children}</div>
        )}
        {actions && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, justifyContent: 'center' }}>{actions}</div>
        )}
      </div>
    </div>
  )
}
