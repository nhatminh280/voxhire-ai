import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App.jsx'
import { ToastProvider } from './components/ui.jsx'
import './styles.css'

// A deploy replaces the hashed chunks; an open tab that fails to preload one reloads to pick up the new build.
window.addEventListener('vite:preloadError', () => window.location.reload())

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <BrowserRouter>
      <ToastProvider><App /></ToastProvider>
    </BrowserRouter>
  </StrictMode>,
)
