import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import { api, getToken, setToken } from '../api/client'
import { AuthProvider, useAuth } from './AuthContext'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

function Session() {
  const { user } = useAuth()
  return <span>{user?.display_name ?? 'Signed out'}</span>
}

it('keeps the session during an outage and recovers on reconnect', async () => {
  const container = document.createElement('div')
  const root = createRoot(container)
  setToken('test-session')
  const request = vi.spyOn(api, 'get')
    .mockRejectedValueOnce(new Error('Timeout'))
    .mockResolvedValueOnce({ data: { display_name: 'Test student' } } as never)
  try {
    await act(async () => root.render(<AuthProvider><Session /></AuthProvider>))
    expect(container.textContent).toContain('Retry connection')
    expect(getToken()).toBe('test-session')
    await act(async () => { window.dispatchEvent(new Event('online')) })
    expect(container.textContent).toContain('Test student')
    expect(request).toHaveBeenCalledTimes(2)
  } finally {
    act(() => root.unmount())
    request.mockRestore()
    setToken(null)
  }
})
