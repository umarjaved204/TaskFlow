import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, test } from 'vitest'
import { queryClient } from '../api'
import { app, open, refuse, serve, SESSION, type Handler } from '../testing'

const API = '/api/admin/v1'
const VISITOR = { ...SESSION, read_only: true }
const page = (...items: object[]) => Response.json({ items, next_cursor: null })
const TIME = '2026-01-01T00:00:00Z'
const JOB = {
  id: '00000000-0000-7000-8000-000000000001',
  queue: 'emails',
  task: 'fail',
  status: 'failed',
  priority: 0,
  timeout_seconds: 60,
  max_retries: 0,
  failure_count: 1,
  failure_reason: 'retries_exhausted',
  cancel_requested_at: null,
  schedule: null,
  scheduled_for: null,
  ready_at: TIME,
  created_at: TIME,
}
const QUEUE = {
  name: 'emails',
  paused_at: null,
  waiting: 0,
  running: 0,
  default_timeout_seconds: 60,
  max_retries: 5,
  retry_initial_delay_seconds: 5,
  retry_multiplier: 2,
  retry_max_delay_seconds: 900,
  concurrency_limit: null,
}
const SCHEDULE = {
  name: 'report',
  cron: '0 * * * *',
  timezone: 'UTC',
  queue: 'emails',
  task: 'hello',
  next_run_at: TIME,
  paused_at: null,
}
const DATA: Record<string, Handler> = {
  [`GET ${API}/applications/a/jobs`]: () => page(JOB),
  [`GET ${API}/applications/a/jobs/${JOB.id}`]: () =>
    Response.json({ ...JOB, payload: null, result: null, error_type: 'E', error_message: 'e' }),
  [`GET ${API}/applications/a/jobs/${JOB.id}/attempts`]: () => page(),
  [`GET ${API}/applications/a/queues`]: () => page(QUEUE),
  [`GET ${API}/applications/a/schedules`]: () => page(SCHEDULE),
  [`GET ${API}/applications/a/keys`]: () => page(),
}
// Each screen, what shows that it has loaded, and the buttons that change something.
const SCREENS = [
  ['/applications', 'a-app', ['New application', 'Disable a-app']],
  ['/applications/a', 'Active', ['Disable application', 'New key']],
  ['/applications/a/failed', JOB.id.slice(-12), [`Retry job ${JOB.id}`]],
  [`/applications/a/jobs/${JOB.id}`, 'Failed', ['Retry job']],
  ['/applications/a/queues', 'Active', ['Pause emails', 'Edit emails']],
  ['/applications/a/schedules', 'Active', ['Pause report', 'Delete report']],
] as const

test.each(SCREENS)('a visitor finds no actions on %s, and the admin does', async (path, sign, names) => {
  const { answers } = serve([app('a')], DATA)
  answers[`GET ${API}/session`] = () => Response.json(VISITOR)
  const { unmount } = open(path)
  const main = () => within(screen.getByRole('main'))
  await waitFor(() => expect(main().getAllByText(sign).length).toBeGreaterThan(0))
  expect(main().queryAllByRole('button')).toEqual([])
  expect(main().getByText('Read-only demo.')).toBeTruthy()
  unmount()

  answers[`GET ${API}/session`] = () => Response.json(SESSION)
  queryClient.clear()
  open(path)
  for (const name of names) expect(await screen.findByRole('button', { name })).toBeTruthy()
  expect(screen.queryByText('Read-only demo.')).toBeNull()
})

test('a visitor is not led to the audit log, and API keys are not asked for', async () => {
  const { fetch } = serve([app('a')], {
    ...DATA,
    [`GET ${API}/session`]: () => Response.json(VISITOR),
  })
  open('/applications/a')
  expect(await screen.findByText('The demo does not show API keys')).toBeTruthy()
  expect(screen.getAllByRole('link', { name: 'Workers' }).length).toBeGreaterThan(0)
  expect(screen.queryByRole('link', { name: 'Audit log' })).toBeNull()
  expect(fetch.mock.calls.filter(([url]) => url.includes('/keys'))).toEqual([])
})

const signedOut = { [`GET ${API}/session`]: () => refuse(401, 'Sign in first.') }

test('the sign-in page offers the demo only if there is one', async () => {
  const { fetch } = serve([], signedOut)
  open('/')
  await screen.findByLabelText('Password')
  await waitFor(() =>
    expect(fetch.mock.calls.some(([url]) => url === `${API}/session/demo`)).toBe(true),
  )
  expect(screen.queryByRole('button', { name: 'View demo' })).toBeNull()
})

test('the demo opens without a password, or says why not', async () => {
  let full = true
  serve([app('a')], {
    ...signedOut,
    [`GET ${API}/session/demo`]: () => Response.json({ available: true }),
    [`POST ${API}/session/demo`]: () =>
      full ? refuse(429, 'Too many demos.') : Response.json(VISITOR, { status: 201 }),
  })
  open('/')
  const view = await screen.findByRole('button', { name: 'View demo' })
  fireEvent.click(view)
  expect((await screen.findByRole('alert')).textContent).toBe('Too many demos.')
  full = false
  fireEvent.click(view)
  expect(await screen.findByRole('heading', { name: 'Overview', level: 1 })).toBeTruthy()
  expect(screen.getByText('Read-only demo.')).toBeTruthy()
})
