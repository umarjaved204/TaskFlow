import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

const api = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // The dashboard's content security policy allows no data: URIs.
  build: { assetsInlineLimit: 0, rolldownOptions: { input: ['index.html', 'docs.html'] } },
  server: { proxy: { '/api': api, '/readyz': api, '/openapi.json': api } },
  test: { environment: 'jsdom', setupFiles: 'src/test-setup.ts', include: ['src/**/*.test.tsx'] },
})
