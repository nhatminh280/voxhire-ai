import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { initials } from '../lib/format.js'
import { useT } from '../i18n/I18nProvider.jsx'

export function Button({ variant = '', size = '', loading, children, className = '', ...p }) {
  return (
    <button className={`btn ${variant} ${size} ${className}`} disabled={loading || p.disabled} {...p}>
      {loading && <span className="spinner" />}{children}
    </button>
  )
}

export const Pill = ({ tone = '', dot, live, children, title }) => (
  <span className={`pill ${tone}`} title={title}>{dot && <i className={`dot ${live ? 'live' : ''}`} />}{children}</span>
)

export const Card = ({ title, caps, actions, children, className = '', raised }) => (
  <section className={`card ${raised ? 'raised' : ''} ${className}`}>
    {(title || caps || actions) && (
      <div className="card-head">
        <div className="grow">{caps && <div className="caps">{caps}</div>}{title && <h3>{title}</h3>}</div>
        {actions}
      </div>
    )}
    {children}
  </section>
)

export const Field = ({ label, children, hint }) => (
  <label className="field"><span>{label}</span>{children}{hint && <small className="muted-2 small">{hint}</small>}</label>
)

export const Switch = ({ checked, onChange, disabled, label, title }) => (
  <label className="row gap-8" title={title} style={{ cursor: disabled ? 'not-allowed' : 'pointer' }}>
    <span className="switch"><input type="checkbox" checked={!!checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} /><i /></span>
    {label && <span className="small">{label}</span>}
  </label>
)

export const Segmented = ({ value, options, onChange, disabled }) => (
  <div className="seg">
    {options.map(([v, l]) => <button key={v} type="button" className={value === v ? 'on' : ''} disabled={disabled} onClick={() => onChange(v)}>{l}</button>)}
  </div>
)

export const NumberStepper = ({ value, min = 0, max = 99, onChange, disabled }) => (
  <span className="stepper">
    <button type="button" disabled={disabled || value <= min} onClick={() => onChange(value - 1)}>−</button>
    <span>{value}</span>
    <button type="button" disabled={disabled || value >= max} onClick={() => onChange(value + 1)}>+</button>
  </span>
)

export const Avatar = ({ name }) => <span className="avatar">{initials(name)}</span>
export const Spinner = () => <span className="spinner" />

// A failed page load: the error and a retry, instead of a skeleton that never ends.
export function LoadError({ message, onRetry }) {
  const { t } = useT()
  return <div className="alert danger"><span>{message}</span><Button size="sm" className="right" onClick={onRetry}>{t('common.retry')}</Button></div>
}

export function CopyPill({ value, label }) {
  const { t } = useT()
  const [done, setDone] = useState(false)
  return (
    <span className="copy" title={value}>
      <span>{value}</span>
      <button type="button" onClick={() => { navigator.clipboard?.writeText(value); setDone(true); setTimeout(() => setDone(false), 1200) }}>{done ? t('common.copied') : (label ?? t('common.copy'))}</button>
    </span>
  )
}

export function Modal({ title, caps, onClose, children, wide, footer }) {
  const { t } = useT()
  useEffect(() => {
    const k = (e) => e.key === 'Escape' && onClose?.()
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose?.()}>
      <div className={`modal ${wide ? 'wide' : ''}`} role="dialog" aria-modal="true">
        <div className="modal-head">
          <div className="grow">{caps && <div className="caps">{caps}</div>}<h2>{title}</h2></div>
          {onClose && <button className="btn ghost icon" onClick={onClose} aria-label={t('common.close')}>✕</button>}
        </div>
        {children}
        {footer && <div className="row mt-24" style={{ justifyContent: 'flex-end' }}>{footer}</div>}
      </div>
    </div>
  )
}

export const Empty = ({ children }) => <div className="cradle muted center" style={{ padding: 28 }}>{children}</div>

export function Score({ value, max = 100, label }) {
  return (
    <div>
      {label && <div className="caps">{label}</div>}
      <div className="score">{value ?? '—'}<small> / {max}</small></div>
      <div className="bar mt-8"><i style={{ width: `${value == null ? 0 : (100 * value) / max}%` }} /></div>
    </div>
  )
}

const ToastCtx = createContext(() => {})
export function ToastProvider({ children }) {
  const [items, setItems] = useState([])
  const push = useCallback((text, err) => {
    const id = Math.random()
    setItems((x) => [...x, { id, text, err }])
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), err ? 6000 : 3000)
  }, [])
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toast-wrap">{items.map((i) => <div key={i.id} className={`toast ${i.err ? 'err' : ''}`}>{i.text}</div>)}</div>
    </ToastCtx.Provider>
  )
}
export const useToast = () => useContext(ToastCtx)

export const Logo = () => (
  <span className="brand"><span className="brand-mark"><svg width="16" height="16" viewBox="0 0 32 32"><path d="M6 8l10 17 10-17" stroke="#00E599" strokeWidth="4" fill="none" strokeLinecap="round" /></svg></span>VoxHire</span>
)
