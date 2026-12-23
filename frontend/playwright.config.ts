import { defineConfig, type PlaywrightTestProject } from '@playwright/test'
import { existsSync } from 'node:fs'

const python = existsSync('../.venv/bin/python') ? '.venv/bin/python' : 'python3'
const firstPort = Number(process.env.KAKAPO_E2E_PORT ?? 18793)

function studio(port: number, name: string, browser: PlaywrightTestProject['use']): PlaywrightTestProject {
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid Studio test port')
  const baseURL = `http://127.0.0.1:${port}`
  return {
    name,
    // Each project owns a disposable workspace. Editors within it share state.
    workers: 1,
    use: { ...browser, baseURL },
    webServer: {
      command: 'cd .. && PYTHONPATH=src:. ' + python + ' frontend/tests/serve.py',
      env: { KAKAPO_E2E_PORT: String(port) },
      url: `${baseURL}/api/info`,
      timeout: 45000,
    },
  }
}

export default defineConfig({
  testDir: 'tests',
  testMatch: '*.e2e.ts',
  workers: 2,
  timeout: 30000,
  use: {
    headless: true,
    viewport: { width: 1320, height: 850 },
    trace: 'retain-on-failure',
  },
  projects: [
    studio(firstPort, 'chrome', { browserName: 'chromium', channel: 'chrome' }),
    studio(firstPort + 1, 'webkit', { browserName: 'webkit' }),
  ],
})
