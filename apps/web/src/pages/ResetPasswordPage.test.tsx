// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import ResetPasswordPage from './ResetPasswordPage'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

async function flushUi() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
    await new Promise((r) => setTimeout(r, 0))
  })
}

describe('ResetPasswordPage mail capability state machine', () => {
  let container: HTMLDivElement | null = null
  let root: ReturnType<typeof createRoot> | null = null

  beforeEach(() => {
    vi.spyOn(api, 'post').mockResolvedValue({ data: { message: 'sent' } } as never)
  })

  afterEach(() => {
    if (root) {
      act(() => {
        root?.unmount()
      })
      root = null
    }
    container?.remove()
    container = null
    vi.restoreAllMocks()
  })

  function mount(path = '/forgot-password') {
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
    act(() => {
      root!.render(
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/forgot-password" element={<ResetPasswordPage />} />
            <Route path="/reset-password" element={<ResetPasswordPage />} />
          </Routes>
        </MemoryRouter>,
      )
    })
  }

  it('starts in loading state and disables submit until confirmed true', async () => {
    let resolveCap!: (val: unknown) => void
    vi.spyOn(api, 'get').mockImplementation(
      () => new Promise((res) => { resolveCap = res }),
    )
    mount()
    const btn = container!.querySelector('button[type="submit"]') as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    expect(container!.textContent).toContain('Checking mail availability')

    resolveCap({ data: { email_delivery_configured: true } })
    await flushUi()
    expect(btn.disabled).toBe(false)
    expect(btn.textContent).toContain('Request reset')
  })

  it('keeps submit disabled and shows Retry check on HTTP 500 or malformed capability payload', async () => {
    vi.spyOn(api, 'get').mockRejectedValueOnce(new Error('500'))
    mount()
    await flushUi()
    const btn = container!.querySelector('button[type="submit"]') as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    expect(container!.textContent).toContain('Could not confirm')
    const form = container!.querySelector('form')!
    act(() => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    })
    expect(api.post).not.toHaveBeenCalled()

    vi.spyOn(api, 'get').mockResolvedValueOnce({ data: { unexpected: 1 } } as never)
    const retryBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Retry check'),
    )!
    act(() => {
      retryBtn.click()
    })
    await flushUi()
    expect(btn.disabled).toBe(true)
    expect(container!.textContent).toContain('Could not confirm')
  })

  it('allows recovery retry to transition into available when true arrives', async () => {
    vi.spyOn(api, 'get')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ data: { email_delivery_configured: true } } as never)
    mount()
    await flushUi()
    const btn = container!.querySelector('button[type="submit"]') as HTMLButtonElement
    expect(btn.disabled).toBe(true)

    const retryBtn = Array.from(container!.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Retry check'),
    )!
    act(() => {
      retryBtn.click()
    })
    await flushUi()
    expect(btn.disabled).toBe(false)
  })
})
