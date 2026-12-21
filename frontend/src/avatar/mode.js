// Which face the AI interviewer shows (experiment, default off): `?avatar=2d`, anything else keeps the orb.
// The choice is kept for the tab, so it survives the lobby -> phase redirect; `?avatar=orb` switches it off again.
const MODES = ['orb', '2d']
const KEY = 'voxhire.avatar'

export function avatarMode() {
  try {
    const q = new URLSearchParams(window.location.search).get('avatar')
    if (q) { sessionStorage.setItem(KEY, MODES.includes(q) ? q : 'orb'); return MODES.includes(q) ? q : 'orb' }
    const s = sessionStorage.getItem(KEY)
    return MODES.includes(s) ? s : 'orb'
  } catch {
    return 'orb'
  }
}
