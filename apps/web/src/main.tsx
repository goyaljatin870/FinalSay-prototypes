import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import { AuthProvider } from './auth/AuthContext'
import './styles.css'

// Restore subpath deep links redirected through public/404.html (e.g. GitHub Pages).
try {
  const redirectPath = sessionStorage.getItem('finalsay_spa_redirect')
  if (redirectPath) {
    sessionStorage.removeItem('finalsay_spa_redirect')
    if (
      redirectPath.startsWith(import.meta.env.BASE_URL) &&
      redirectPath !== window.location.pathname + window.location.search + window.location.hash
    ) {
      window.history.replaceState(null, '', redirectPath)
    }
  }
} catch {
  // Ignore restricted storage environments.
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>,
)
