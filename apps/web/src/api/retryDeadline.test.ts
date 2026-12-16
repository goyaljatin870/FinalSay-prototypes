import { AxiosError } from 'axios'
import { expect, it, vi } from 'vitest'
import { api } from './client'

it('keeps the entire GET including the initial timeout within 25 seconds', async () => {
  vi.useFakeTimers()
  try {
    const started = Date.now()
    const attempts: number[] = []
    const elapsed = api.get('/health/ready', {
      adapter: config => new Promise((_, reject) => {
        attempts.push(config.timeout ?? 0)
        setTimeout(() => reject(new AxiosError('timeout', 'ECONNABORTED', config)), config.timeout)
      }),
    }).then(() => { throw new Error('Expected timeout') }, () => Date.now() - started)
    await vi.advanceTimersByTimeAsync(90_000)
    expect(attempts.length).toBeGreaterThan(0)
    expect(await elapsed, JSON.stringify(attempts)).toBeLessThanOrEqual(25_000)
  } finally {
    vi.useRealTimers()
  }
})
