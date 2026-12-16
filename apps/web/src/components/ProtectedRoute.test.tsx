// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ProtectedRoute from './ProtectedRoute'

const mockAuth = vi.fn()
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => mockAuth(),
}))

describe('ProtectedRoute', () => {
  let container: HTMLDivElement | null = null

  afterEach(() => {
    container?.remove()
    container = null
    vi.clearAllMocks()
  })

  function renderWithRoute(initialPath: string, roles?: Array<'student' | 'admin' | 'reviewer' | 'issuer'>) {
    container = document.createElement('div')
    document.body.appendChild(container)
    const root = createRoot(container)
    act(() => {
      root.render(
        <MemoryRouter initialEntries={[initialPath]}>
          <Routes>
            <Route path="/login" element={<div>Login View</div>} />
            <Route path="/onboarding/college" element={<div>College Onboarding</div>} />
            <Route
              path="/protected"
              element={
                <ProtectedRoute roles={roles}>
                  <div>Protected Content</div>
                </ProtectedRoute>
              }
            />
          </Routes>
        </MemoryRouter>,
      )
    })
    return { root, text: () => container?.textContent ?? '' }
  }

  it('shows loading state while auth resolves', () => {
    mockAuth.mockReturnValue({ user: null, loading: true })
    const view = renderWithRoute('/protected')
    expect(view.text()).toContain('Loading')
  })

  it('redirects unauthenticated visitors to /login', () => {
    mockAuth.mockReturnValue({ user: null, loading: false })
    const view = renderWithRoute('/protected')
    expect(view.text()).toContain('Login View')
  })

  it('blocks unauthorized roles with Not authorized view', () => {
    mockAuth.mockReturnValue({
      user: { id: 1, email: 's@example.com', role: 'student', institution_id: 1 },
      loading: false,
    })
    const view = renderWithRoute('/protected', ['admin'])
    expect(view.text()).toContain('Not authorized')
    expect(view.text()).not.toContain('Protected Content')
  })

  it('redirects students without institution_id to onboarding', () => {
    mockAuth.mockReturnValue({
      user: { id: 2, email: 's2@example.com', role: 'student', institution_id: null },
      loading: false,
    })
    const view = renderWithRoute('/protected', ['student'])
    expect(view.text()).toContain('College Onboarding')
  })

  it('renders children for authorized user', () => {
    mockAuth.mockReturnValue({
      user: { id: 3, email: 'r@example.com', role: 'reviewer', institution_id: null },
      loading: false,
    })
    const view = renderWithRoute('/protected', ['reviewer'])
    expect(view.text()).toContain('Protected Content')
  })
})
