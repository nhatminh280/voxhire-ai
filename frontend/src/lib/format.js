export const TZ = 'Asia/Ho_Chi_Minh'
const locale = (lang) => (lang === 'vi' ? 'vi-VN' : 'en-GB')
export const fmtTime = (iso, lang = 'en') => iso ? new Date(iso).toLocaleString(locale(lang), { timeZone: TZ, weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
export const fmtClock = (iso, lang = 'en') => iso ? new Date(iso).toLocaleTimeString(locale(lang), { timeZone: TZ, hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'
export const fmtHM = (iso, lang = 'en') => iso ? new Date(iso).toLocaleTimeString(locale(lang), { timeZone: TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }) : '—'
export const fmtDate = (iso, lang = 'en') => iso ? new Date(iso).toLocaleDateString(locale(lang), lang === 'vi' ? { timeZone: TZ, day: '2-digit', month: '2-digit', year: 'numeric' } : { timeZone: TZ, day: 'numeric', month: 'short', year: 'numeric' }) : '—'
export const mmss = (s) => { s = Math.max(0, Math.floor(s)); const m = Math.floor(s / 60); return `${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` }
export const initials = (name) => (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase()
// <input type=datetime-local> value in the display zone (Asia/Ho_Chi_Minh = UTC+7, no DST)
export const toLocalInput = (iso) => { const d = iso ? new Date(iso) : new Date(Date.now() + 3600e3); const t = new Date(d.getTime() + 7 * 3600e3); return t.toISOString().slice(0, 16) }
export const fromLocalInput = (v) => new Date(new Date(v + ':00Z').getTime() - 7 * 3600e3).toISOString()
// The event kinds the detectors and the server send; their words are t('kind.<code>').
export const KINDS = [
  'gaze_away', 'multiple_faces', 'phone_detected', 'tab_switch', 'secondary_monitor', 'device_change', 'key_shortcut', 'paste_large',
  'detection_unsupported', 'code_paste', 'face_absent', 'low_light', 'gaze_down', 'gaze_down_sustained', 'video_frozen',
  'recording_gap', 'speech_during_oa', 'other_voice',
]
// A kind's words in the UI language; a kind this build does not know stays as the backend sent it.
export const kindLabel = (kind, t) => (KINDS.includes(kind) ? t(`kind.${kind}`) : kind)
export const LANG_LABEL = { python: 'Python', javascript: 'JavaScript', java: 'Java', cpp: 'C++' }
