// Which face the AI interviewer shows: the 2D robot by default; `?avatar=orb` switches to the orb, `?avatar=2d` back.
// The choice is kept for the tab, so it survives the lobby -> phase redirect.
const MODES = ['orb', '2d']
const DEFAULT = '2d'
const KEY = 'voxhire.avatar'

export function avatarMode() {
  try {
    const q = new URLSearchParams(window.location.search).get('avatar')
    if (q) { sessionStorage.setItem(KEY, MODES.includes(q) ? q : DEFAULT); return MODES.includes(q) ? q : DEFAULT }
    const s = sessionStorage.getItem(KEY)
    return MODES.includes(s) ? s : DEFAULT
  } catch {
    return 'orb' // no readable URL or storage: keep the long-standing orb
  }
}
