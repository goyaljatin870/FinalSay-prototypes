import { AxiosError, AxiosHeaders } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, errorMessage, getToken, isTransientColdStartError, safeHttpUrl, setToken, warmBackend } from './client'

describe('safeHttpUrl', () => {
  it('allows http and https URLs and rejects unsafe schemes', () => {
    expect(safeHttpUrl('https://vtu.ac.in/notice.pdf')).toBe('https://vtu.ac.in/notice.pdf')
    expect(safeHttpUrl('http://example.edu/circular')).toBe('http://example.edu/circular')
    expect(safeHttpUrl('javascript:alert(1)')).toBeNull()
    expect(safeHttpUrl('data:text/html,<script>alert(1)</script>')).toBeNull()
    expect(safeHttpUrl('   ')).toBeNull()
    expect(safeHttpUrl(null)).toBeNull()
  })
})

describe('token storage', () => {
  afterEach(() => {
    setToken(null)
  })

  it('stores, reads, and clears the bearer token', () => {
    expect(getToken()).toBeNull()
    setToken('jwt-sample-token')
    expect(getToken()).toBe('jwt-sample-token')
    setToken(null)
    expect(getToken()).toBeNull()
  })
})

describe('errorMessage', () => {
  it('distinguishes login 401 from expired-session 401', () => {
    const headers = new AxiosHeaders()
    const loginErr = new AxiosError(
      'Unauthorized',
      'ERR_BAD_REQUEST',
      { headers, url: '/auth/login' },
      null,
      { status: 401, statusText: 'Unauthorized', headers, config: { headers }, data: {} },
    )
    const sessionErr = new AxiosError(
      'Unauthorized',
      'ERR_BAD_REQUEST',
      { headers, url: '/admin/stats' },
      null,
      { status: 401, statusText: 'Unauthorized', headers, config: { headers }, data: {} },
    )
    expect(errorMessage(loginErr)).toBe('The email or password is incorrect.')
    expect(errorMessage(sessionErr)).toBe('Your session has expired. Please log in again.')
  })

  it('prefers server validation detail and handles network errors', () => {
    const headers = new AxiosHeaders()
    const serverErr = new AxiosError(
      'Conflict',
      'ERR_BAD_REQUEST',
      { headers, url: '/auth/register' },
      null,
      { status: 409, statusText: 'Conflict', headers, config: { headers }, data: { detail: 'Email already registered' } },
    )
    const netErr = new AxiosError('Network Error', 'ERR_NETWORK', { headers })
    expect(errorMessage(serverErr)).toBe('Email already registered')
    expect(errorMessage(netErr)).toContain('Cannot reach FinalSay')
    expect(errorMessage(new Error('other'))).toBe('Something went wrong. Please try again.')
    vi.restoreAllMocks()
  })

  it('identifies transient cold-start errors without falsely matching 4xx validation', () => {
    const headers = new AxiosHeaders()
    const netErr = new AxiosError('Network Error', 'ERR_NETWORK', { headers })
    const badGateway = new AxiosError(
      'Bad Gateway',
      'ERR_BAD_RESPONSE',
      { headers },
      null,
      { status: 502, statusText: 'Bad Gateway', headers, config: { headers }, data: {} },
    )
    const conflict = new AxiosError(
      'Conflict',
      'ERR_BAD_REQUEST',
      { headers },
      null,
      { status: 409, statusText: 'Conflict', headers, config: { headers }, data: {} },
    )
    expect(isTransientColdStartError(netErr)).toBe(true)
    expect(isTransientColdStartError(badGateway)).toBe(true)
    expect(isTransientColdStartError(conflict)).toBe(false)
  })
})

describe('warmBackend deduplication', () => {
  it('coalesces concurrent warmup calls within the cooldown window', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-16T01:00:00Z'))
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({ data: { status: 'ok' } } as never)

    await Promise.all([warmBackend(), warmBackend(), warmBackend()])
    expect(getSpy).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(16_000)
    await warmBackend()
    expect(getSpy).toHaveBeenCalledTimes(2)

    getSpy.mockRestore()
    vi.useRealTimers()
  })
})
