import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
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
    {options.map(([v, l]) => <button key={v} type="button" aria-pressed={value === v} className={value === v ? 'on' : ''} disabled={disabled} onClick={() => onChange(v)}>{l}</button>)}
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

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'

export function Modal({ title, caps, onClose, children, wide, footer }) {
  const { t } = useT()
  const box = useRef(null)
  const close = useRef(onClose)
  close.current = onClose
  const trigger = useRef(document.activeElement) // read at first render, before a child's autoFocus moves focus
  useEffect(() => { // focus moves in on open, Tab stays inside, focus goes back to the trigger on close
    const back = trigger.current
    const node = box.current
    // first stop: an explicit [data-autofocus], else the first text field (what autoFocus in these dialogs meant), else the box
    if (!node.contains(document.activeElement)) (node.querySelector('[data-autofocus], textarea:not([disabled]), input:not([disabled]):not([type=checkbox]):not([type=radio])') || node).focus()
    const k = (e) => {
      if (e.key === 'Escape') return close.current?.()
      if (e.key !== 'Tab') return
      const f = [...node.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null)
      if (!f.length) return e.preventDefault()
      const first = f[0], last = f[f.length - 1]
      if (e.shiftKey && (document.activeElement === first || document.activeElement === node)) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', k)
    return () => { window.removeEventListener('keydown', k); back?.focus?.() }
  }, [])
  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose?.()}>
      <div ref={box} tabIndex={-1} className={`modal ${wide ? 'wide' : ''}`} role="dialog" aria-modal="true" aria-label={typeof title === 'string' ? title : undefined} style={{ outline: 'none' }}>
        <div className="modal-head">
          <div className="grow">{caps && <div className="caps">{caps}</div>}<h2>{title}</h2></div>
          {onClose && <button className="btn ghost icon" onClick={onClose} aria-label={t('common.close')}><Icon name="close" /></button>}
        </div>
        {children}
        {footer && <div className="row mt-24" style={{ justifyContent: 'flex-end' }}>{footer}</div>}
      </div>
    </div>
  )
}

export const Empty = ({ children, action }) => (
  <div className="cradle muted center" style={{ padding: 28 }}>
    <div>{children}</div>
    {action && <div className="empty-action">{action}</div>}
  </div>
)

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
      <div className="toast-wrap" role="status" aria-live="polite">{items.map((i) => <div key={i.id} className={`toast ${i.err ? 'err' : ''}`}>{i.text}</div>)}</div>
    </ToastCtx.Provider>
  )
}
export const useToast = () => useContext(ToastCtx)

const LogoMark = () => (
  <span className="brand-mark"><svg width="16" height="16" viewBox="0 0 32 32" aria-hidden="true"><path d="M6 8l10 17 10-17" stroke="currentColor" strokeWidth="4" fill="none" strokeLinecap="round" /></svg></span>
)
// With `to` (the HR shell) the logo is the link home; on login, candidate and interviewer pages it is only a mark.
export const Logo = ({ to, label }) => (to
  ? <Link to={to} className="brand" aria-label={label}><LogoMark />VoxHire</Link>
  : <span className="brand"><LogoMark />VoxHire</span>)

// Line icons (24px grid, stroke = currentColor). Decorative unless a label is given.
const ICONS = {
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12.5l4.5 4.5L19 7',
  plus: 'M12 5v14M5 12h14',
  arrowRight: 'M5 12h14M13 6l6 6-6 6',
  arrowLeft: 'M19 12H5M11 6l-6 6 6 6',
  chevronRight: 'M9 6l6 6-6 6',
  chevronDown: 'M6 9l6 6 6-6',
  external: 'M14 4h6v6M20 4l-9 9M19 14v5H5V5h5',
  refresh: 'M20 12a8 8 0 1 1-2.34-5.66M20 4v5h-5',
  alert: 'M12 4l9 16H3zM12 10v4M12 17v.5',
  play: 'M8 5l11 7-11 7z',
  report: 'M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6',
  user: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0',
  logout: 'M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10',
  mail: 'M4 6h16v12H4zM4 7l8 6 8-6',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  users: 'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM2 21a7 7 0 0 1 14 0M16 3.5a4 4 0 0 1 0 7.5M18 14.5a6 6 0 0 1 4 6.5',
  book: 'M5 5a2 2 0 0 1 2-2h12v15H7a2 2 0 0 0-2 2zM5 20a2 2 0 0 0 2 2h12v-4',
}
export const Icon = ({ name, size = 16, label }) => (
  <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill={name === 'play' ? 'currentColor' : 'none'} stroke="currentColor"
    strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
    <path d={ICONS[name]} />
  </svg>
)

// In-app replacement for window.confirm / window.prompt.
//   const ask = useConfirm()
//   if (await ask({ title, body, confirmLabel, tone: 'danger' })) …            → true | null
//   const note = await ask({ title, input: { label, required, type, initial } }) → string | null
// null always means "cancelled".
const ConfirmCtx = createContext(async () => null)
export function ConfirmProvider({ children }) {
  const [req, setReq] = useState(null)
  const ask = useCallback((opts) => new Promise((resolve) => setReq({ ...opts, resolve, id: Date.now() + Math.random() })), [])
  const done = (v) => { req.resolve(v); setReq(null) }
  return (
    <ConfirmCtx.Provider value={ask}>
      {children}
      {req && <AskDialog key={req.id} req={req} onDone={done} />}
    </ConfirmCtx.Provider>
  )
}
export const useConfirm = () => useContext(ConfirmCtx)

function AskDialog({ req, onDone }) {
  const { t } = useT()
  const inp = req.input
  const [v, setV] = useState(inp?.initial ?? '')
  const bad = !!inp?.required && !String(v).trim()
  const submit = () => { if (!bad) onDone(inp ? v : true) }
  return (
    <Modal caps={req.caps} title={req.title} onClose={() => onDone(null)}
      footer={<>
        {/* a destructive question starts on the safe answer, so Enter never deletes by accident */}
        <Button variant="ghost" onClick={() => onDone(null)} data-autofocus={!inp && req.tone === 'danger' ? true : undefined}>{req.cancelLabel || t('common.back')}</Button>
        <Button variant={req.tone || 'primary'} disabled={bad} onClick={submit} data-autofocus={!inp && req.tone !== 'danger' ? true : undefined}>{req.confirmLabel || t('common.ok')}</Button>
      </>}>
      {req.body && <p className="muted">{req.body}</p>}
      {inp && (
        <form className={req.body ? 'mt-16' : ''} onSubmit={(e) => { e.preventDefault(); submit() }}>
          <Field label={inp.label} hint={inp.hint}>
            <input data-autofocus className="input" type={inp.type || 'text'} min={inp.min} value={v} placeholder={inp.placeholder} onChange={(e) => setV(e.target.value)} />
          </Field>
        </form>
      )}
    </Modal>
  )
}
