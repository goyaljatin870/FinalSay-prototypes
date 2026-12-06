import { Component, lazy, Suspense, type ErrorInfo, type ReactNode } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import NavBar from './components/NavBar'
import ProtectedRoute from './components/ProtectedRoute'
import { useAuth } from './auth/AuthContext'

class RouteErrorBoundary extends Component<
  { children: ReactNode },
  { hasError: boolean }
> {
  state = { hasError: false }

  static getDerivedStateFromError(): { hasError: boolean } {
    return { hasError: true }
  }

  componentDidCatch(error: Error, _info: ErrorInfo): void {
    const msg = error?.message ?? ''
    const isChunkError =
      msg.includes('Failed to fetch dynamically imported module') ||
      msg.includes('Importing a module script failed') ||
      msg.includes('Loading chunk')
    if (isChunkError && typeof window !== 'undefined') {
      const key = 'finalsay_chunk_reload'
      if (!sessionStorage.getItem(key)) {
        sessionStorage.setItem(key, '1')
        window.location.reload()
      }
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="narrow">
          <div className="card">
            <h1>Unable to load this page</h1>
            <p className="muted">
              A newer version of FinalSay may have been deployed, or a network interruption occurred.
            </p>
            <button type="button" onClick={() => window.location.reload()}>
              Reload page
            </button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

const LoginPage = lazy(() => import('./pages/LoginPage'))
const RegisterPage = lazy(() => import('./pages/RegisterPage'))
const ResetPasswordPage = lazy(() => import('./pages/ResetPasswordPage'))
const ProfilePage = lazy(() => import('./pages/ProfilePage'))
const SubmitPage = lazy(() => import('./pages/student/SubmitPage'))
const HistoryPage = lazy(() => import('./pages/student/HistoryPage'))
const ResultPage = lazy(() => import('./pages/student/ResultPage'))
const NoticesPage = lazy(() => import('./pages/student/NoticesPage'))
const AlertsPage = lazy(() => import('./pages/student/AlertsPage'))
const CollegeOnboardingPage = lazy(() => import('./pages/CollegeOnboardingPage'))

const QueuePage = lazy(() => import('./pages/reviewer/QueuePage'))
const CasePage = lazy(() => import('./pages/reviewer/CasePage'))
const BenchmarkPage = lazy(() => import('./pages/reviewer/BenchmarkPage'))
const AdminDashboardPage = lazy(() => import('./pages/admin/AdminDashboardPage'))
const UsersPage = lazy(() => import('./pages/admin/UsersPage'))
const SourcesPage = lazy(() => import('./pages/admin/SourcesPage'))
const AdminNoticesPage = lazy(() => import('./pages/admin/NoticesPage'))
const ProvenancePage = lazy(() => import('./pages/admin/ProvenancePage'))
const PublishPage = lazy(() => import('./pages/issuer/PublishPage'))

// The landing route sends each role to its natural home screen.
function Home() {
  const { user } = useAuth()
  if (!user) return <Navigate to="/login" replace />
  switch (user.role) {
    case 'reviewer':
      return <Navigate to="/reviewer/queue" replace />
    case 'admin':
      return <Navigate to="/admin/dashboard" replace />
    case 'issuer':
      return <Navigate to="/issuer/publish" replace />
    default:
      return <Navigate to={user.institution_id ? '/notices' : '/onboarding/college'} replace />
  }
}

export default function App() {
  return (
    <div className="app">
      <NavBar />
      <main className="content">
        <RouteErrorBoundary>
          <Suspense fallback={<p className="muted" role="status">Loading page…</p>}>
            <Routes>
            <Route path="/" element={<Home />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
          <Route path="/forgot-password" element={<ResetPasswordPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route
            path="/profile"
            element={
              <ProtectedRoute>
                <ProfilePage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/onboarding/college"
            element={
              <ProtectedRoute roles={['student']}>
                <CollegeOnboardingPage />
              </ProtectedRoute>
            }
          />

          {/* Student */}
          <Route
            path="/submit"
            element={
              <ProtectedRoute roles={['student']}>
                <SubmitPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/history"
            element={
              <ProtectedRoute roles={['student', 'admin']}>
                <HistoryPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/result/:id"
            element={
              <ProtectedRoute>
                <ResultPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/notices"
            element={
              <ProtectedRoute>
                <NoticesPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/alerts"
            element={
              <ProtectedRoute roles={['student']}>
                <AlertsPage />
              </ProtectedRoute>
            }
          />

          {/* Reviewer */}
          <Route
            path="/reviewer/queue"
            element={
              <ProtectedRoute roles={['reviewer', 'admin']}>
                <QueuePage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/reviewer/case/:id"
            element={
              <ProtectedRoute roles={['reviewer', 'admin']}>
                <CasePage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/reviewer/benchmark"
            element={
              <ProtectedRoute roles={['reviewer']}>
                <BenchmarkPage />
              </ProtectedRoute>
            }
          />

          {/* Admin */}
          <Route
            path="/admin/dashboard"
            element={
              <ProtectedRoute roles={['admin']}>
                <AdminDashboardPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/users"
            element={
              <ProtectedRoute roles={['admin']}>
                <UsersPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/sources"
            element={
              <ProtectedRoute roles={['admin']}>
                <SourcesPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/notices"
            element={
              <ProtectedRoute roles={['admin']}>
                <AdminNoticesPage />
              </ProtectedRoute>
            }
          />
          <Route
            path="/admin/provenance"
            element={
              <ProtectedRoute roles={['admin']}>
                <ProvenancePage />
              </ProtectedRoute>
            }
          />

          {/* Issuer */}
          <Route
            path="/issuer/publish"
            element={
              <ProtectedRoute roles={['issuer']}>
                <PublishPage />
              </ProtectedRoute>
            }
          />

          <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </Suspense>
        </RouteErrorBoundary>
      </main>
    </div>
  )
}
