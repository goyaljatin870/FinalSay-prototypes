import axios, { AxiosError, type InternalAxiosRequestConfig } from 'axios'

// Single axios instance. Base URL is the same-origin /api path; in dev the Vite
// proxy forwards it to the FastAPI backend at 127.0.0.1:8000.
export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || '/api',
  timeout: 60000,
})

/** Pre-warm Azure Container Apps when an unauthenticated entry page mounts. */
export function warmBackend(): void {
  void api.get('/health/ready').catch(() => {})
}

interface RetryableConfig extends InternalAxiosRequestConfig {
  __retryCount?: number
}

const COLD_START_MAX_RETRIES = 4
const COLD_START_RETRY_STATUSES = new Set([502, 503, 504])

export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (!trimmed) return null
  try {
    const parsed = new URL(trimmed)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.toString() : null
  } catch {
    return null
  }
}

const TOKEN_KEY = 'finalsay_token'

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token)
    } else {
      localStorage.removeItem(TOKEN_KEY)
    }
  } catch {
    // Ignore storage access errors in restricted browsing modes.
  }
}

// Attach the bearer token to every request when present.
api.interceptors.request.use((config) => {
  const token = getToken()
  if (token) {
    config.headers = config.headers ?? {}
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

export function isTransientColdStartError(err: unknown): boolean {
  if (!(err instanceof AxiosError)) return false
  const status = err.response?.status
  return (
    err.code === 'ERR_NETWORK' ||
    err.code === 'ECONNABORTED' ||
    !err.response ||
    (status !== undefined && COLD_START_RETRY_STATUSES.has(status))
  )
}

// Retry safe idempotent GET/HEAD requests briefly when Azure Container Apps wakes from idle.
api.interceptors.response.use(
  (response) => response,
  async (err: unknown) => {
    if (!(err instanceof AxiosError) || !err.config) {
      return Promise.reject(err)
    }
    const config = err.config as RetryableConfig
    if (err.code === 'ERR_CANCELED' || config.signal?.aborted) {
      return Promise.reject(err)
    }
    const method = (config.method ?? 'get').toLowerCase()
    const status = err.response?.status
    const isTransient = isTransientColdStartError(err)
    const retryCount = config.__retryCount ?? 0

    if ((method === 'get' || method === 'head') && isTransient && retryCount < COLD_START_MAX_RETRIES) {
      config.__retryCount = retryCount + 1
      await new Promise((resolve) => setTimeout(resolve, 1500 * config.__retryCount!))
      return api.request(config)
    }
    const urlPath = config.url ?? ''
    if (
      status === 401 &&
      !urlPath.includes('/auth/login') &&
      getToken() !== null &&
      typeof window !== 'undefined'
    ) {
      window.dispatchEvent(new CustomEvent('finalsay-auth-expired'))
    }
    return Promise.reject(err)
  },
)

// Turn backend error payloads into readable messages for the UI.
export function errorMessage(err: unknown): string {
  if (err instanceof AxiosError) {
    const detail = err.response?.data?.detail
    const status = err.response?.status
    if (typeof detail === 'string' && detail.trim().length > 0) return detail
    if (Array.isArray(detail) && detail.length > 0) {
      return `Please check your information: ${detail
        .map((d: { msg?: string }) => d.msg ?? 'invalid value')
        .join('; ')}`
    }
    if (status === 409) {
      return 'Conflict: That resource or email already exists, or an operation is in progress.'
    }
    if (status === 502 || status === 504) {
      return 'The server took too long to respond. Please try again.'
    }
    if (status === 503) {
      return detail || 'The server is temporarily busy. Please wait a moment and try again.'
    }
    if (err.code === 'ECONNABORTED') {
      return 'The request timed out. Please try again.'
    }
    if (err.code === 'ERR_NETWORK' || !err.response) {
      return 'Cannot reach FinalSay. Check that the app is running and try again.'
    }
    if (status === 401) {
      const reqUrl = err.config?.url ?? ''
      return reqUrl.includes('/auth/login')
        ? 'The email or password is incorrect.'
        : 'Your session has expired. Please log in again.'
    }
    if (status === 422) return 'Please check the information and try again.'
    if (status === 429) return 'Too many attempts. Please wait and try again.'
    if (status && status >= 400) return 'FinalSay could not accept that request.'
  }
  return 'Something went wrong. Please try again.'
}

