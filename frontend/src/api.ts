import { MutationCache, QueryCache, QueryClient, queryOptions } from '@tanstack/react-query'

/** A read_only one belongs to a visitor of the demo. */
export type Session = { csrf_token: string; expires_at: string; read_only: boolean }
export type Application = {
  id: string
  name: string
  created_at: string
  disabled_at: string | null
}
export type Readiness = {
  status: 'ready' | 'degraded' | 'unavailable'
  postgres: 'up' | 'down'
  /** Null if the API could not tell. */
  redis: 'up' | 'down' | null
}
export type QueueSettings = {
  default_timeout_seconds: number
  max_retries: number
  retry_initial_delay_seconds: number
  retry_multiplier: number
  retry_max_delay_seconds: number
  concurrency_limit: number | null
}
export type Queue = QueueSettings & {
  name: string
  paused_at: string | null
  waiting: number
  running: number
}
export type Schedule = {
  name: string
  cron: string
  timezone: string
  queue: string
  task: string
  next_run_at: string | null
  paused_at: string | null
}
export type JobStatus =
  | 'scheduled'
  | 'pending'
  | 'queued'
  | 'running'
  | 'retrying'
  | 'completed'
  | 'failed'
  | 'cancelled'
export type JobSummary = {
  id: string
  queue: string
  task: string
  status: JobStatus
  priority: number
  timeout_seconds: number
  max_retries: number
  failure_count: number
  failure_reason: 'retries_exhausted' | 'non_retryable' | null
  cancel_requested_at: string | null
  schedule: string | null
  scheduled_for: string | null
  ready_at: string
  created_at: string
}
export type Job = JobSummary & {
  payload: unknown
  result: unknown
  error_type: string | null
  error_message: string | null
}
export type Attempt = {
  attempt: number
  ready_at: string
  started_at: string
  finished_at: string | null
  outcome: 'completed' | 'failed' | 'released' | 'cancelled' | null
  retry_delay_seconds: number | null
  error_type: string | null
  error_message: string | null
}
export type ApiKey = {
  name: string
  prefix: string
  created_at: string
  expires_at: string | null
  revoked_at: string | null
}
export type Worker = {
  id: string
  host: string
  state: 'active' | 'draining' | 'stopped' | 'dead'
  busy: number
  slots: number
  /** As application/queue. Null if it serves every queue. */
  queues: string[] | null
  /** What the busy slots run, longest running first. */
  jobs: { id: string; application_id: string; task: string }[]
  started_at: string
  last_seen_at: string
}
export type Overview = {
  unfinished: Record<'scheduled' | 'pending' | 'queued' | 'running' | 'retrying', number>
  /** Attempts of the last hour. */
  completed: number
  failed: number
  /** Without those that are stopped or dead. */
  workers: number
  busy: number
  slots: number
}
export const PERIODS = ['hour', 'day', 'week'] as const
export type Period = (typeof PERIODS)[number]
/** Times are in seconds, and null if no attempt ended. */
export type Stats = {
  completed: number
  failed: number
  waiting_median: number | null
  waiting_p95: number | null
  running_median: number | null
  running_p95: number | null
}
export type Bucket = Stats & { start: string; end: string }
export type Analytics = { total: Stats; buckets: Bucket[] }
export type AuditRecord = {
  id: string
  actor: string
  action: string
  target: string
  application: string | null
  settings: Record<string, unknown> | null
  created_at: string
}
export type Page<T> = { items: T[]; next_cursor: string | null }

const POLL_MS = 2000
const TIMEOUT_MS = 10_000 // so that an API that hangs shows as unreachable

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** For a request that is not valid. A field is a path, such as "body.max_retries". */
    readonly details: { field: string; message: string }[] = [],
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
    throw new ApiError(response.status, message, answer?.error?.details)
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

/** Asked by the sign-in page. Unlike other queries, it is not repeated. */
export const demoQuery = queryOptions({
  queryKey: ['session', 'demo'],
  queryFn: ({ signal }) => request<{ available: boolean }>('/session/demo', { signal }),
  refetchInterval: false,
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

export const queuesQuery = (applicationId: string) =>
  queryOptions({
    queryKey: ['queues', applicationId],
    queryFn: ({ signal }) =>
      request<{ items: Queue[] }>(`/applications/${applicationId}/queues`, { signal }),
  })

export const schedulesQuery = (applicationId: string) =>
  queryOptions({
    queryKey: ['schedules', applicationId],
    queryFn: ({ signal }) =>
      request<{ items: Schedule[] }>(`/applications/${applicationId}/schedules`, { signal }),
  })

export type JobFilter = { queue: string; status: string; cursor: string }

export const jobsQuery = (applicationId: string, filter: JobFilter) =>
  pageQuery<JobSummary>(
    ['jobs', applicationId, 'list'],
    `/applications/${applicationId}/jobs`,
    filter,
  )

/** A job with its attempts, newest first. Null if there is no such job. */
export const jobQuery = (applicationId: string, jobId: string) =>
  queryOptions({
    queryKey: ['jobs', applicationId, 'one', jobId],
    queryFn: async ({ signal }): Promise<{ job: Job; attempts: Attempt[] } | null> => {
      const path = `/applications/${applicationId}/jobs/${encodeURIComponent(jobId)}`
      try {
        // One after the other: once the job has ended, so has its last attempt.
        const job = await request<Job>(path, { signal })
        const { items } = await request<{ items: Attempt[] }>(`${path}/attempts`, { signal })
        return { job, attempts: items.reverse() }
      } catch (error) {
        // 422: what is in the address is not an ID.
        if (error instanceof ApiError && [404, 422].includes(error.status)) return null
        throw error
      }
    },
    // These never change again. A failed job can, because it can be retried.
    refetchInterval: ({ state }) =>
      ['completed', 'cancelled'].includes(state.data?.job.status ?? '') ? false : POLL_MS,
  })

/** Changes something of an application, and refreshes what is on the screen before it returns. */
export async function change(
  applicationId: string,
  kind: 'jobs' | 'queues' | 'schedules' | 'keys',
  path: string,
  options: Options = { method: 'POST' },
) {
  await request(`/applications/${applicationId}/${kind}/${path}`, options)
  await queryClient.invalidateQueries({ queryKey: [kind, applicationId] })
}

/** A query for one page of a list. Empty parameters are left out. */
function pageQuery<T>(queryKey: string[], path: string, parameters: Record<string, string>) {
  return queryOptions({
    queryKey: [...queryKey, parameters],
    queryFn: ({ signal }) => {
      const query = new URLSearchParams(Object.entries(parameters).filter(([, value]) => value))
      return request<Page<T>>(`${path}?${query}`, { signal })
    },
  })
}

export const keysQuery = (applicationId: string, cursor: string) =>
  pageQuery<ApiKey>(['keys', applicationId], `/applications/${applicationId}/keys`, { cursor })

export const workersQuery = (cursor: string) =>
  pageQuery<Worker>(['workers'], '/workers', { cursor })

export const auditQuery = (application_id: string, cursor: string) =>
  pageQuery<AuditRecord>(['audit'], '/audit', { application_id, cursor })

export const overviewQuery = queryOptions({
  queryKey: ['overview'],
  queryFn: ({ signal }) => request<Overview>('/overview', { signal }),
})

export const analyticsQuery = (period: Period) =>
  queryOptions({
    queryKey: ['analytics', period],
    queryFn: ({ signal }) => request<Analytics>(`/analytics?period=${period}`, { signal }),
    refetchInterval: 30_000, // it reads every attempt of the period
  })

export const readinessQuery = queryOptions({
  queryKey: ['readiness'],
  queryFn: async ({ signal }): Promise<Readiness> => {
    try {
      return await request<Readiness>('/readiness', { signal })
    } catch (error) {
      // Without Postgres the API cannot check the session, and says only that.
      if (error instanceof ApiError && error.status === 503) {
        return { status: 'unavailable', postgres: 'down', redis: null }
      }
      throw error
    }
  },
})
