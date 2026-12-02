import { defineConfig, devices } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const configDir = path.dirname(fileURLToPath(import.meta.url))
const backendDir = path.resolve(configDir, '../../backend')
const isWin = process.platform === 'win32'
const venvPython = path.join(backendDir, isWin ? '.venv\\Scripts\\python.exe' : '.venv/bin/python')
const pythonExe =
  process.env.FINALSAY_E2E_PYTHON ||
  (fs.existsSync(venvPython) ? venvPython : isWin ? 'python' : 'python3')

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  use: {
    baseURL: 'http://127.0.0.1:5174',
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: [
    {
      command: `"${pythonExe}" -m finalsay.tests.e2e_server`,
      cwd: backendDir,
      url: 'http://127.0.0.1:8100/health',
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: 'npx vite --host 127.0.0.1 --port 5174 --strictPort',
      url: 'http://127.0.0.1:5174',
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        ...process.env,
        VITE_API_URL: '',
        VITE_BASE_URL: '/',
        FINALSAY_API_PROXY_TARGET: 'http://127.0.0.1:8100',
      },
    },
  ],
})
