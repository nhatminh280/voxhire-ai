// Mirror of backend/app/normalize.py (SOW-01 §5).
export function normEmail(v) {
  if (!v || !v.trim()) return null
  return v.trim().toLowerCase()
}

export function normPhone(v) {
  if (!v || !v.trim()) return null
  let d = v.replace(/\D/g, '')
  if (d.startsWith('84') && (d.length === 11 || d.length === 12)) d = '0' + d.slice(2)
  if (d.length < 9 || d.length > 15) return null
  return d
}
