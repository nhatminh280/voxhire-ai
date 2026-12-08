export const TZ = 'Asia/Ho_Chi_Minh'
const locale = (lang) => (lang === 'vi' ? 'vi-VN' : 'en-GB')
export const fmtTime = (iso, lang = 'en') => iso ? new Date(iso).toLocaleString(locale(lang), { timeZone: TZ, weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
export const fmtClock = (iso, lang = 'en') => iso ? new Date(iso).toLocaleTimeString(locale(lang), { timeZone: TZ, hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'
export const fmtHM = (iso, lang = 'en') => iso ? new Date(iso).toLocaleTimeString(locale(lang), { timeZone: TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }) : '—'
export const mmss = (s) => { s = Math.max(0, Math.floor(s)); const m = Math.floor(s / 60); return `${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` }
export const initials = (name) => (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase()
// <input type=datetime-local> value in the display zone (Asia/Ho_Chi_Minh = UTC+7, no DST)
export const toLocalInput = (iso) => { const d = iso ? new Date(iso) : new Date(Date.now() + 3600e3); const t = new Date(d.getTime() + 7 * 3600e3); return t.toISOString().slice(0, 16) }
export const fromLocalInput = (v) => new Date(new Date(v + ':00Z').getTime() - 7 * 3600e3).toISOString()
export const KIND_LABEL = {
  gaze_away: 'Looked away', multiple_faces: 'Another face', phone_detected: 'Phone visible', tab_switch: 'Left the page',
  secondary_monitor: 'Second screen', device_change: 'Device changed', key_shortcut: 'Shortcut', paste_large: 'Large paste',
  detection_unsupported: 'Not checked', code_paste: 'Code pasted',
  face_absent: 'Face not visible', low_light: 'Low light', gaze_down: 'Looked down', gaze_down_sustained: 'Looked down for long',
  video_frozen: 'Video frozen', recording_gap: 'Recording gap', speech_during_oa: 'Speech during the test', other_voice: 'Another voice',
}
export const LANG_LABEL = { python: 'Python', javascript: 'JavaScript', java: 'Java', cpp: 'C++' }
