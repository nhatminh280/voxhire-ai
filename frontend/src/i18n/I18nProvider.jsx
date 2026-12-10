import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { candidateLang, normLang, translate } from '../lib/i18n.js'
import en from './en.js'
import vi from './vi.js'

const DICTS = { en, vi }
const KEY = 'vx_lang'

const initialLang = () => {
  try { const s = localStorage.getItem(KEY); if (s) return normLang(s) } catch { /* private mode */ }
  return normLang(typeof navigator !== 'undefined' ? navigator.language : 'en')
}

// A string in a fixed language, whatever the UI language is (the candidate hears the case language in a screening). Stable.
const tFor = (l, k, v) => translate(DICTS, normLang(l), k, v)

const I18nCtx = createContext({ lang: 'en', t: (k, v) => translate(DICTS, 'en', k, v), tFor, setLang: () => {} })

// Children are never remounted on a language change (no key={lang}), so typed form data survives a switch.
export function I18nProvider({ children }) {
  const [lang, setLangState] = useState(initialLang)
  // setLang(lang, { persist: false }) changes the UI language without writing vx_lang (candidate pages follow the case language).
  const setLang = useCallback((l, { persist = true } = {}) => {
    const n = normLang(l)
    setLangState(n)
    if (persist) { try { localStorage.setItem(KEY, n) } catch { /* private mode */ } }
  }, [])
  useEffect(() => { document.documentElement.lang = lang }, [lang])
  const value = useMemo(() => ({
    lang, setLang, t: (k, v) => translate(DICTS, lang, k, v), tFor,
  }), [lang, setLang])
  return <I18nCtx.Provider value={value}>{children}</I18nCtx.Provider>
}

export const useT = () => useContext(I18nCtx)

export function LangToggle() {
  const { lang, setLang, t } = useT()
  return (
    <button className="btn ghost sm" type="button" title={t('common.langToggle')} aria-label={t('common.langToggle')}
      onClick={() => setLang(lang === 'vi' ? 'en' : 'vi')}>
      {lang === 'vi' ? 'EN' : 'VI'}
    </button>
  )
}

// Candidate pages: the UI follows the candidate's pick for this session, else the case language, else the browser.
// Never writes vx_lang (that key is the HR / interviewer preference).
const overrideKey = (sid) => `vx_lang_c_${sid}`
export const candidateOverride = (sid) => { try { return sessionStorage.getItem(overrideKey(sid)) } catch { return null } }

export function useCaseLang(caseLang, sid) {
  const { setLang } = useT()
  const target = candidateLang({ caseLang, override: candidateOverride(sid), browser: typeof navigator !== 'undefined' ? navigator.language : 'en' })
  useEffect(() => { setLang(target, { persist: false }) }, [target, setLang])
}

// The VI/EN button of a candidate page: remembers the pick for this session only.
export function CandidateLangToggle({ sid }) {
  const { lang, setLang, t } = useT()
  const next = lang === 'vi' ? 'en' : 'vi'
  const pick = () => {
    try { sessionStorage.setItem(overrideKey(sid), next) } catch { /* private mode */ }
    setLang(next, { persist: false })
  }
  return (
    <button className="btn ghost sm" type="button" title={t('common.langToggle')} aria-label={t('common.langToggle')} onClick={pick}>
      {next.toUpperCase()}
    </button>
  )
}
