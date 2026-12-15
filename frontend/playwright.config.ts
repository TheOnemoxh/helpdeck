import { defineConfig } from '@playwright/test'

// Runs against a live stack: API on :8000 and the built app on :4173 (see CI or README).
export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:4173',
    channel: process.env.PW_CHANNEL,
    trace: 'retain-on-failure',
  },
  webServer: process.env.E2E_BASE_URL
    ? undefined
    : { command: 'npm run preview -- --port 4173 --strictPort', port: 4173, reuseExistingServer: true },
})
