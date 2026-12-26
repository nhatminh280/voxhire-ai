// Number formatting for the HR overview. A missing figure is '—', never NaN or an empty cell.
export const fmtPct = (rate) => (rate === null || rate === undefined ? '—' : `${Math.round(rate * 100)}%`)

// Change against the previous period: '+3', '−2' (U+2212), '±0'; null when there is no previous period.
export function fmtDelta(cur, prev) {
  if (prev === null || prev === undefined) return null
  const d = cur - prev
  return d > 0 ? `+${d}` : d < 0 ? `\u2212${-d}` : '±0'
}

export const fmtDays = (n, lang = 'en') => {
  if (n === null || n === undefined) return '—'
  const s = n.toFixed(1)
  return lang === 'vi' ? s.replace('.', ',') : s
}

// A figure with at most one decimal, in the UI language's decimal separator; '—' when missing.
export const fmtNum = (n, lang = 'en') => {
  if (n === null || n === undefined) return '—'
  const s = Number.isInteger(n) ? String(n) : n.toFixed(1)
  return lang === 'vi' ? s.replace('.', ',') : s
}
