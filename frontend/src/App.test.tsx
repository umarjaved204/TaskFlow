import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { App } from './App'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('shows the state the API reports, including on a 503', async () => {
  const body = { status: 'unavailable', postgres: 'down', redis: 'up' }
  vi.stubGlobal('fetch', async () => Response.json(body, { status: 503 }))
  render(<App />)
  expect(await screen.findByText('API unavailable. Postgres down, Redis up.')).toBeTruthy()
})

test('says so when the API cannot be reached', async () => {
  vi.stubGlobal('fetch', async () => new Response('Bad gateway', { status: 502 }))
  render(<App />)
  expect(await screen.findByText('The API is not reachable.')).toBeTruthy()
})
