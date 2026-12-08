import { Component } from 'react'
import { useT } from '../i18n/I18nProvider.jsx'

function Fallback() {
  const { t } = useT()
  return (
    <div className="full-center">
      <div className="alert danger">
        <span>{t('candidate.errorBoundary')}</span>
        <button type="button" className="btn sm" onClick={() => window.location.reload()}>{t('common.reload')}</button>
      </div>
    </div>
  )
}

// Catches a render error (or a lazy chunk that failed to load) below it, so the page never goes blank.
export default class ErrorBoundary extends Component {
  state = { error: null }

  static getDerivedStateFromError(error) { return { error } }

  componentDidCatch(error) { console.error(error) }

  render() {
    if (!this.state.error) return this.props.children
    return <Fallback />
  }
}
