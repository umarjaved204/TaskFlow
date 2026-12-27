import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'e2e',
  // One password is checked at a time, so two tests cannot sign in together.
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  use: {
    baseURL: process.env.TASKFLOW_URL ?? 'http://127.0.0.1:8000',
    trace: 'retain-on-failure',
  },
})
