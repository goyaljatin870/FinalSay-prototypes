import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { AxiosError } from 'axios'
import { api, getToken, isTransientColdStartError, setToken } from '../api/client'
import { clearResultCache } from '../api/resultCache'
import type { Token, UserOut } from '../api/types'

interface AuthState {
  user: UserOut | null
  loading: boolean
  sessionNotice: string
  clearSessionNotice: () => void
  login: (email: string, password: string) => Promise<void>
  register: (
    email: string,
    password: string,
    displayName?: string,
    institutionId?: number,
  ) => Promise<void>
  updateInstitution: (institutionId: number) => Promise<void>
  updateProfile: (payload: { display_name?: string | null; institution_id?: number | null }) => Promise<void>
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>
  logout: () => void
}

const AuthContext = createContext<AuthState | undefined>(undefined)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserOut | null>(null)
  const [loading, setLoading] = useState(true)
  const [sessionNotice, setSessionNotice] = useState('')

  const requestId = useRef(0)
  const [offline, setOffline] = useState(false)
  const clearSessionNotice = useCallback(() => setSessionNotice(''), [])

  const loadMe = useCallback(async () => {
    const id = ++requestId.current
    const token = getToken()
    setOffline(false)
    if (!token) {
      setUser(null)
      setLoading(false)
      return
    }
    setLoading(true)
    try {
      const res = await api.get<UserOut>('/auth/me')
      if (id !== requestId.current || token !== getToken()) return
      setUser(res.data)
    } catch (err) {
      if (id !== requestId.current || token !== getToken()) return
      // Only clear the session on explicit auth rejection; keep the token across
      // transient cold-start 502/503/504 or network blips.
      const status = err instanceof AxiosError ? err.response?.status : undefined
      if (status === 401 || status === 403) {
        setToken(null)
        clearResultCache()
        setUser(null)
      } else {
        setOffline(true)
      }
    } finally {
      if (id === requestId.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadMe()
  }, [loadMe])

  useEffect(() => {
    const onExpired = () => {
      requestId.current++
      setOffline(false)
      setLoading(false)
      setToken(null)
      clearResultCache()
      setUser(null)
      setSessionNotice('Your session expired. Please log in again.')
    }
    const onStorage = (ev: StorageEvent) => {
      if (ev.key !== 'finalsay_token') return
      clearResultCache()
      requestId.current++
      setUser(null)
      setOffline(false)
      setLoading(false)
      if (!ev.newValue) {
        setSessionNotice('Signed out in another tab.')
      } else {
        void loadMe()
      }
    }
    window.addEventListener('finalsay-auth-expired', onExpired)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener('finalsay-auth-expired', onExpired)
      window.removeEventListener('storage', onStorage)
    }
  }, [loadMe])

  const login = useCallback(async (email: string, password: string) => {
    const id = ++requestId.current
    setSessionNotice('')
    try {
      sessionStorage.removeItem('finalsay_logged_out')
    } catch {
      // Ignore storage errors.
    }
    // OAuth2 password flow: form-encoded body with `username`/`password`.
    const body = new URLSearchParams()
    body.set('username', email)
    body.set('password', password)
    const postLogin = () =>
      api.post<Token>('/auth/login', body, {
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      })
    let res
    try {
      res = await postLogin()
    } catch (err) {
      if (!isTransientColdStartError(err)) throw err
      // Wake Azure Container Apps via GET /health/ready (which auto-retries) before retrying POST.
      await api.get('/health/ready')
      res = await postLogin()
    }
    if (requestId.current !== id) return
    setToken(res.data.access_token)
    clearResultCache()
    await loadMe()
  }, [loadMe])

  const register = useCallback(
    async (email: string, password: string, displayName?: string, institutionId?: number) => {
      // Public registration always creates a student account server-side; no
      // role is sent (privileged roles are provisioned by an admin/seed).
      const payload = {
        email,
        password,
        display_name: displayName || null,
        institution_id: institutionId ?? null,
      }
      try {
        await api.post('/auth/register', payload)
      } catch (err) {
        if (!isTransientColdStartError(err)) throw err
        await api.get('/health/ready')
        try {
          await api.post('/auth/register', payload)
        } catch (retryErr) {
          // If the first POST actually created the user before the response dropped,
          // logging in with the just-submitted password verifies ownership cleanly.
          if (retryErr instanceof AxiosError && retryErr.response?.status === 409) {
            try {
              await login(email, password)
              return
            } catch {
              throw retryErr
            }
          }
          throw retryErr
        }
      }
      // Registration does not return a token; log in immediately after.
      await login(email, password)
    },
    [login],
  )

  const updateInstitution = useCallback(async (institutionId: number) => {
    const res = await api.patch<UserOut>('/auth/me/institution', {
      institution_id: institutionId,
    })
    setUser(res.data)
  }, [])

  const updateProfile = useCallback(
    async (payload: { display_name?: string | null; institution_id?: number | null }) => {
      const res = await api.patch<UserOut>('/auth/me', payload)
      setUser(res.data)
    },
    [],
  )

  const changePassword = useCallback(async (currentPassword: string, newPassword: string) => {
    const res = await api.post<{ message: string; access_token?: string }>(
      '/auth/change-password',
      {
        current_password: currentPassword,
        new_password: newPassword,
      },
    )
    if (res.data?.access_token) {
      setToken(res.data.access_token)
    }
  }, [])

  const logout = useCallback(() => {
    requestId.current++
    setLoading(false)
    setOffline(false)
    const activeToken = getToken()
    if (activeToken) {
      void api
        .post('/auth/logout', undefined, {
          headers: { Authorization: `Bearer ${activeToken}` },
        })
        .catch(() => {})
    }
    setToken(null)
    clearResultCache()
    setSessionNotice('')
    setUser(null)
  }, [])

  useEffect(() => {
    if (!offline) return
    const retry = () => void loadMe()
    window.addEventListener('online', retry)
    return () => window.removeEventListener('online', retry)
  }, [offline, loadMe])

  const value = useMemo<AuthState>(
    () => ({
      user,
      loading,
      sessionNotice,
      clearSessionNotice,
      login,
      register,
      updateInstitution,
      updateProfile,
      changePassword,
      logout,
    }),
    [user, loading, sessionNotice, clearSessionNotice, login, register, updateInstitution, updateProfile, changePassword, logout],
  )

  if (offline) return (
    <main className="narrow">
      <div className="card">
        <h1>Could not reconnect</h1>
        <p role="status">The server may still be starting. Your session has been kept.</p>
        <button onClick={() => void loadMe()}>Retry connection</button>
        <button onClick={logout}>Sign out</button>
      </div>
    </main>
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
