import { QueryClientProvider } from '@tanstack/react-query'
import { act, render } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { vi } from 'vitest'
import { queryClient, type Application, type Overview } from './api'
import { routes } from './routes'

export const SESSION = { csrf_token: 'token-1', expires_at: '2030-01-01T00:00:00Z', read_only: false }
export const READY = { status: 'ready', postgres: 'up', redis: 'up' }
export const OVERVIEW: Overview = {
  unfinished: { scheduled: 0, pending: 0, queued: 0, running: 0, retrying: 0 },
  completed: 0,
  failed: 0,
  workers: 1,
  busy: 0,
  slots: 4,
}

export function app(id: string, disabled_at: string | null = null): Application {
  return { id, name: `${id}-app`, created_at: '2026-01-01T00:00:00Z', disabled_at }
}

export type Handler = (init: RequestInit, url: string) => Response | Promise<Response>

export function refuse(status: number, message: string) {
  return Response.json({ error: { code: 'x', message } }, { status })
}

/** Answers like the API does for a signed-in admin, except where a handler is given. */
export function serve(applications: Application[], handlers: Record<string, Handler> = {}) {
  const answers: Record<string, Handler> = {
    'GET /api/admin/v1/session': () => Response.json(SESSION),
    'GET /api/admin/v1/applications': () =>
      Response.json({ items: applications, next_cursor: null }),
    'GET /api/admin/v1/overview': () => Response.json(OVERVIEW),
    'GET /api/admin/v1/session/demo': () => Response.json({ available: false }),
    'GET /api/admin/v1/readiness': () => Response.json(READY),
    ...handlers,
  }
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    const answer = answers[`${init.method ?? 'GET'} ${url.split('?')[0]}`]
    if (!answer) throw new Error(`Unexpected request: ${init.method} ${url}`)
    return answer(init, url)
  })
  vi.stubGlobal('fetch', fetch)
  return { fetch, answers }
}

export function open(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  const { unmount } = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return Object.assign(router, { unmount })
}

export const refresh = () => act(() => queryClient.refetchQueries())
