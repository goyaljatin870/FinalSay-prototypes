import axios, { AxiosError, type InternalAxiosRequestConfig } from 'axios'

// Single axios instance. Base URL is the same-origin /api path; in dev the Vite
// proxy forwards it to the FastAPI backend at 127.0.0.1:8000.
export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || '/api',
  timeout: 20000,
})

export const SUBMIT_TIMEOUT_MS = 60_000

let warmupInFlight: Promise<void> | null = null
let lastWarmupAt = 0
const WARMUP_COOLDOWN_MS = 15_000

/** Deduplicated pre-warm for Azure Container Apps when an entry page mounts. */
export function warmBackend(): Promise<void> {
  const now = Date.now()
  if (warmupInFlight) return warmupInFlight
  if (now - lastWarmupAt < WARMUP_COOLDOWN_MS) return Promise.resolve()
  lastWarmupAt = now
  warmupInFlight = api
    .get('/health/ready', { timeout: 10000 })
    .then(() => undefined)
    .catch(() => undefined)
    .finally(() => {
      warmupInFlight = null
    })
  return warmupInFlight
}

interface RetryableConfig extends InternalAxiosRequestConfig {
  __retryCount?: number
  __retryDeadline?: number
  __baseTimeout?: number
}

const COLD_START_MAX_RETRIES = 3
const RETRY_OVERALL_BUDGET_MS = 25_000
const COLD_START_RETRY_STATUSES = new Set([502, 503, 504])

function sleepAbortable(ms: number, signal?: AbortSignal | { aborted?: boolean; addEventListener?: (t: string, cb: () => void, o?: { once?: boolean }) => void }): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(() => resolve(), ms)
    signal?.addEventListener?.(
      'abort',
      () => {
        clearTimeout(timer)
        reject(new DOMException('Aborted', 'AbortError'))
      },
      { once: true },
    )
  })
}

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

// Attach the bearer token and initialize the overall GET retry budget before first dispatch.
api.interceptors.request.use((config) => {
  const retryConfig = config as RetryableConfig
  const token = getToken()
  if (token) {
    retryConfig.headers = retryConfig.headers ?? {}
    retryConfig.headers.Authorization = `Bearer ${token}`
  }
  const method = (retryConfig.method ?? 'get').toLowerCase()
  if (method === 'get' || method === 'head') {
    const now = Date.now()
    if (retryConfig.__retryDeadline === undefined) {
      retryConfig.__retryDeadline = now + RETRY_OVERALL_BUDGET_MS
    }
    const callerTimeout = retryConfig.__baseTimeout ?? retryConfig.timeout ?? 20_000
    retryConfig.__baseTimeout = callerTimeout
    const remaining = Math.max(1, retryConfig.__retryDeadline - now)
    retryConfig.timeout = Math.min(callerTimeout, remaining)
  }
  return retryConfig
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
    const deadline = config.__retryDeadline ?? (Date.now() + RETRY_OVERALL_BUDGET_MS)
    config.__retryDeadline = deadline
    const delayMs = Math.min(4000, 1000 * (retryCount + 1))

    if (
      (method === 'get' || method === 'head') &&
      isTransient &&
      retryCount < COLD_START_MAX_RETRIES &&
      Date.now() + delayMs < deadline
    ) {
      config.__retryCount = retryCount + 1
      await sleepAbortable(delayMs, config.signal as AbortSignal | undefined)
      if (config.signal?.aborted) {
        return Promise.reject(err)
      }
      const remaining = deadline - Date.now()
      if (remaining <= 0) {
        return Promise.reject(err)
      }
      const baseTimeout = config.__baseTimeout ?? config.timeout ?? 20_000
      config.timeout = Math.min(baseTimeout, remaining)
      return api.request(config)
    }
    const urlPath = config.url ?? ''
    if (
      status === 401 &&
      !urlPath.includes('/auth/login') &&
      getToken() !== null &&
      config.headers?.Authorization === `Bearer ${getToken()}` &&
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

