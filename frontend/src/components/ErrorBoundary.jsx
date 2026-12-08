import { Component } from 'react'

// Catches a render error (or a lazy chunk that failed to load) below it, so the page never goes blank.
export default class ErrorBoundary extends Component {
  state = { error: null }

  static getDerivedStateFromError(error) { return { error } }

  componentDidCatch(error) { console.error(error) }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="full-center">
        <div className="alert danger">
          <span>Something went wrong while loading this page.</span>
          <button type="button" className="btn sm" onClick={() => window.location.reload()}>Reload</button>
        </div>
      </div>
    )
  }
}
