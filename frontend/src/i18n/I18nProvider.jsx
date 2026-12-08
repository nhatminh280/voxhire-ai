import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { normLang, translate } from '../lib/i18n.js'
import en from './en.js'
import vi from './vi.js'

const DICTS = { en, vi }
const KEY = 'vx_lang'

const initialLang = () => {
  try { const s = localStorage.getItem(KEY); if (s) return normLang(s) } catch { /* private mode */ }
  return normLang(typeof navigator !== 'undefined' ? navigator.language : 'en')
}

const I18nCtx = createContext({ lang: 'en', t: (k, v) => translate(DICTS, 'en', k, v), setLang: () => {} })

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
  const value = useMemo(() => ({ lang, setLang, t: (k, v) => translate(DICTS, lang, k, v) }), [lang, setLang])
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
