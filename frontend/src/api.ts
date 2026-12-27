import { MutationCache, QueryCache, QueryClient, queryOptions } from '@tanstack/react-query'

export type Session = { csrf_token: string; expires_at: string }
export type Application = {
  id: string
  name: string
  created_at: string
  disabled_at: string | null
}
export type Readiness = {
  status: 'ready' | 'degraded' | 'unavailable'
  postgres: 'up' | 'down'
  redis: 'up' | 'down'
}
type Page<T> = { items: T[]; next_cursor: string | null }

const POLL_MS = 2000
const TIMEOUT_MS = 10_000 // so that an API that hangs shows as unreachable

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
  }
}

/** What to tell people about an error of a request. */
export function describe(error: Error): string {
  return error instanceof ApiError ? error.message : 'The API is not reachable.'
}

function withTimeout(signal?: AbortSignal): AbortSignal {
  const timeout = AbortSignal.timeout(TIMEOUT_MS)
  return signal ? AbortSignal.any([signal, timeout]) : timeout
}

type Options = { method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'; body?: unknown; signal?: AbortSignal }

export async function request<T>(
  path: string,
  { method = 'GET', body, signal }: Options = {},
): Promise<T> {
  const headers = new Headers()
  if (body !== undefined) headers.set('Content-Type', 'application/json')
  const session = queryClient.getQueryData(sessionQuery.queryKey)
  if (method !== 'GET' && session) headers.set('X-CSRF-Token', session.csrf_token)
  const response = await fetch(`/api/admin/v1${path}`, {
    method,
    headers,
    body: JSON.stringify(body),
    signal: withTimeout(signal),
  })
  if (!response.ok) {
    const answer = await response.json().catch(() => null)
    const message = answer?.error?.message ?? `The API answered with HTTP ${response.status}.`
    throw new ApiError(response.status, message)
  }
  return response.status === 204 ? (undefined as T) : response.json()
}

/** Without a session every screen is replaced by the sign-in page, and its address stays. */
export function endSession() {
  queryClient.setQueryData(sessionQuery.queryKey, null)
  queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== 'session' })
}

function onError(error: Error) {
  if (error instanceof ApiError && error.status === 401) endSession()
}

export const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError }),
  mutationCache: new MutationCache({ onError }),
  defaultOptions: {
    // Polling stops while the tab is hidden. It is also the retry.
    // 'always', because the API can be on this machine, which works offline.
    queries: { refetchInterval: POLL_MS, retry: false, networkMode: 'always' },
    mutations: { networkMode: 'always' },
  },
})

export const sessionQuery = queryOptions({
  queryKey: ['session'],
  queryFn: async ({ signal }): Promise<Session | null> => {
    try {
      return await request<Session>('/session', { signal })
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return null
      throw error
    }
  },
  // Other requests notice when it ends. Returning to the tab also reads it again.
  refetchInterval: (query) => (query.state.data === undefined ? POLL_MS : false),
})

export const applicationsQuery = queryOptions({
  queryKey: ['applications'],
  queryFn: async ({ signal }) => {
    const found: Application[] = []
    let cursor: string | null = null
    do {
      const query: string = cursor ? `?limit=200&cursor=${cursor}` : '?limit=200'
      const page: Page<Application> = await request(`/applications${query}`, { signal })
      found.push(...page.items)
      cursor = page.next_cursor
    } while (cursor)
    return found.sort((a, b) => a.name.localeCompare(b.name))
  },
})

export const readinessQuery = queryOptions({
  queryKey: ['readiness'],
  queryFn: async ({ signal }): Promise<Readiness> => {
    const response = await fetch('/readyz', { signal: withTimeout(signal) })
    // 503 also carries a readiness body: it means Postgres is down.
    if (!response.ok && response.status !== 503) throw new Error(`HTTP ${response.status}`)
    return response.json()
  },
})
