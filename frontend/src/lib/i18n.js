// Home-grown EN/VI i18n core. Pure JS (no React, no browser globals) so node:test can import it.
export const LANGS = ['en', 'vi']

export const normLang = (x) => (typeof x === 'string' && x.trim().toLowerCase().startsWith('vi') ? 'vi' : 'en')

// The candidate UI language: the candidate's own pick (override), else the case (interview) language, else the browser.
export const candidateLang = ({ caseLang, override, browser } = {}) => normLang(override || caseLang || browser)

// 'link_revoked' -> 'link revoked'
export const humanize = (code) => String(code ?? '').replaceAll('_', ' ')

const isPlural = (v) => v && typeof v === 'object' && 'one' in v && 'other' in v

const lookup = (dict, key) => {
  let cur = dict
  for (const part of String(key).split('.')) {
    if (cur == null || typeof cur !== 'object' || !(part in cur)) return undefined
    cur = cur[part]
  }
  return cur
}

export const hasKey = (dicts, lang, key) => {
  const v = lookup(dicts?.[lang], key)
  return typeof v === 'string' || typeof v === 'function' || isPlural(v)
}

export function translate(dicts, lang, key, vars) {
  let v = lookup(dicts?.[lang], key)
  if (v === undefined || (typeof v === 'object' && !isPlural(v))) v = lookup(dicts?.en, key)
  if (v === undefined || (typeof v === 'object' && !isPlural(v))) return humanize(String(key).split('.').pop())
  if (typeof v === 'function') return String(v(vars))
  if (isPlural(v)) v = vars?.n === 1 ? v.one : v.other
  return String(v).replace(/\{(\w+)\}/g, (m, name) => (vars && name in vars ? String(vars[name]) : m))
}

export function flatKeys(obj, prefix = '') {
  const out = []
  for (const [k, v] of Object.entries(obj ?? {})) {
    const path = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object' && !isPlural(v)) out.push(...flatKeys(v, path))
    else out.push(path)
  }
  return out
}
