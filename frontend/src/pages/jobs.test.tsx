import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, test } from 'vitest'
import type { Attempt, Job } from '../api'
import { app, open, refresh, refuse, serve, type Handler } from '../testing'

const API = '/api/admin/v1/applications/a'
const id = (n: number) => `01990000-0000-7000-8000-${String(n).padStart(12, '0')}`

function job(n: number, values: Partial<Job> = {}): Job {
  return {
    id: id(n),
    queue: 'emails',
    task: 'hello',
    status: 'completed',
    priority: 0,
    timeout_seconds: 300,
    max_retries: 5,
    failure_count: 0,
    failure_reason: null,
    cancel_requested_at: null,
    schedule: null,
    scheduled_for: null,
    ready_at: '2026-01-01T00:00:00Z',
    created_at: '2026-01-01T00:00:00Z',
    payload: null,
    result: null,
    error_type: null,
    error_message: null,
    ...values,
  }
}

function attempt(values: Partial<Attempt> = {}): Attempt {
  return {
    attempt: 1,
    ready_at: '2026-01-01T00:00:00Z',
    started_at: '2026-01-01T00:00:02.500Z',
    finished_at: '2026-01-01T00:01:07.500Z',
    outcome: 'completed',
    retry_delay_seconds: null,
    error_type: null,
    error_message: null,
    ...values,
  }
}

const page = (items: Job[], next_cursor: string | null = null) => () =>
  Response.json({ items, next_cursor })

function serveJobs(handlers: Record<string, Handler>) {
  return serve([app('a')], {
    [`GET ${API}/queues`]: () => Response.json({ items: [{ name: 'emails' }, { name: 'images' }] }),
    ...handlers,
  })
}

/** Serves one job, which the test can change. */
function serveJob(first: Job, attempts: Attempt[] = [], handlers: Record<string, Handler> = {}) {
  const current = { job: first, attempts }
  const served = serveJobs({
    [`GET ${API}/jobs/${first.id}`]: () => Response.json(current.job),
    [`GET ${API}/jobs/${first.id}/attempts`]: () => Response.json({ items: current.attempts }),
    ...handlers,
  })
  return { current, ...served }
}

const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name })
const jobRequests = (fetch: ReturnType<typeof serve>['fetch']) =>
  fetch.mock.calls.map(([url]) => url).filter((url) => url.startsWith(`${API}/jobs`))

test('the filters are read from the address and written to it', async () => {
  const { fetch } = serveJobs({ [`GET ${API}/jobs`]: page([job(1)]) })
  const router = open('/applications/a/jobs?queue=images&status=failed')
  const table = await screen.findByRole('table', { name: 'Jobs' })
  expect(jobRequests(fetch)[0]).toBe(`${API}/jobs?queue=images&status=failed`)
  const link = within(table).getByRole('link', { name: '000000000001' })
  expect(link.getAttribute('href')).toBe(`/applications/a/jobs/${id(1)}`)

  fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } })
  await waitFor(() => expect(router.state.location.search).toBe('?queue=images'))
  await waitFor(() => expect(jobRequests(fetch).at(-1)).toBe(`${API}/jobs?queue=images`))
})

test('it pages to older jobs and back, and a new filter starts at the newest', async () => {
  serveJobs({
    [`GET ${API}/jobs`]: (_, url) => {
      const cursor = new URL(url, 'http://x').searchParams.get('cursor')
      if (cursor === id(2)) return page([job(1)])()
      return cursor === id(3) ? page([job(2)], id(2))() : page([job(3)], id(3))()
    },
  })
  const router = open('/applications/a/jobs')
  const search = () => router.state.location.search
  await screen.findByRole('link', { name: '000000000003' })
  expect(button('Newer').disabled).toBe(true)
  fireEvent.click(button('Older'))
  await screen.findByRole('link', { name: '000000000002' })
  fireEvent.click(button('Older'))
  await screen.findByRole('link', { name: '000000000001' })
  expect(button('Older').disabled).toBe(true)
  fireEvent.click(button('Newer'))
  await screen.findByRole('link', { name: '000000000002' })
  expect(search()).toBe(`?cursor=${id(3)}`)
  fireEvent.click(button('Newer'))
  await screen.findByRole('link', { name: '000000000003' })
  expect(search()).toBe('')

  await act(() => router.navigate(`/applications/a/jobs?cursor=${id(2)}`))
  await screen.findByRole('link', { name: '000000000001' })
  expect(button('Newest')).toBeTruthy()
  fireEvent.change(screen.getByLabelText('Queue'), { target: { value: 'emails' } })
  await waitFor(() => expect(search()).toBe('?queue=emails'))
})

test('no jobs and no matching jobs are different', async () => {
  serveJobs({ [`GET ${API}/jobs`]: page([]) })
  open('/applications/a/jobs')
  expect(await screen.findByRole('heading', { name: 'No jobs yet' })).toBeTruthy()
  fireEvent.change(screen.getByLabelText('State'), { target: { value: 'running' } })
  expect(await screen.findByRole('heading', { name: 'No matching jobs' })).toBeTruthy()
})

test('a job is opened by its ID, and something else is refused', async () => {
  serveJobs({
    [`GET ${API}/jobs`]: page([]),
    [`GET ${API}/jobs/${id(9)}`]: () => refuse(404, 'There is no such job.'),
  })
  const router = open('/applications/a/jobs')
  const field = await screen.findByLabelText('Job ID')
  fireEvent.change(field, { target: { value: '123' } })
  fireEvent.click(button('Open'))
  expect((await screen.findByRole('alert')).textContent).toBe('Enter a whole job ID.')
  fireEvent.change(field, { target: { value: ` ${id(9)} ` } })
  fireEvent.click(button('Open'))
  expect(await screen.findByRole('heading', { name: 'Job not found' })).toBeTruthy()
  expect(router.state.location.pathname).toBe(`/applications/a/jobs/${id(9)}`)
})

test('the job page follows a running job to its end, with its times', async () => {
  const running = attempt({ finished_at: null, outcome: null })
  const { current } = serveJob(job(1, { status: 'running' }), [running])
  open(`/applications/a/jobs/${id(1)}`)
  expect(await screen.findByText('No result yet.')).toBeTruthy()
  expect(screen.getByText('Running for')).toBeTruthy()
  current.job = job(1, { result: null })
  current.attempts = [attempt()]
  await refresh()
  const result = await screen.findByRole('region', { name: 'Result' })
  expect(result.textContent).toBe('null')
  expect(screen.queryByText('No result yet.')).toBeNull()
  expect(screen.getByText('Waited').nextSibling?.textContent).toBe('2.5 s')
  expect(screen.getByText('Ran for').nextSibling?.textContent).toBe('1 min 5 s')
  expect(screen.queryByRole('button', { name: 'Cancel job' })).toBeNull()
})

test('a cancelled running job is stopping until it has ended', async () => {
  const running = job(1, { status: 'running' })
  const { current, fetch } = serveJob(running, [attempt({ finished_at: null, outcome: null })], {
    [`POST ${API}/jobs/${id(1)}/cancel`]: () => {
      current.job = { ...running, cancel_requested_at: '2026-01-01T00:00:05Z' }
      return Response.json(current.job, { status: 202 })
    },
  })
  open(`/applications/a/jobs/${id(1)}`)
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel job' }))
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel job' }))
  expect(await screen.findByText('Stopping.')).toBeTruthy()
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(screen.queryByRole('button', { name: 'Cancel job' })).toBeNull()
  const sent = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
  expect(new Headers(sent?.[1]?.headers).get('X-CSRF-Token')).toBe('token-1')

  current.job = job(1, { status: 'cancelled' })
  current.attempts = [attempt({ outcome: 'cancelled' })]
  await refresh()
  await waitFor(() => expect(screen.queryByText('Stopping.')).toBeNull())
  expect(screen.getByText('None, because the job did not complete.')).toBeTruthy()
})

test('a cancel that came too late is explained, also once the job is seen to have ended', async () => {
  const { current } = serveJob(job(1, { status: 'running' }), [], {
    [`POST ${API}/jobs/${id(1)}/cancel`]: () => refuse(409, 'The job has already completed.'),
  })
  open(`/applications/a/jobs/${id(1)}`)
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel job' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel job' }))
  await within(dialog).findByText('The job has already completed.')
  current.job = job(1)
  await refresh()
  await screen.findByRole('region', { name: 'Result' })
  expect(within(dialog).getByRole('alert').textContent).toBe('The job has already completed.')
})

test('payloads, results and errors are plain text', async () => {
  const html = '<img src=x onerror=alert(1)>'
  serveJob(job(1, { status: 'failed', payload: { html }, error_type: html, error_message: html }), [
    attempt({ outcome: 'failed', error_type: html, error_message: html }),
  ])
  open(`/applications/a/jobs/${id(1)}`)
  expect((await screen.findByRole('region', { name: 'Payload' })).textContent).toContain(html)
  expect(document.querySelector('img')).toBeNull()
})

test('a long payload is cut until all of it is asked for', async () => {
  serveJob(job(1, { payload: `${'x'.repeat(200_000)}end` }))
  open(`/applications/a/jobs/${id(1)}`)
  const payload = await screen.findByRole('region', { name: 'Payload' })
  expect(payload.textContent.length).toBeLessThan(10_100)
  fireEvent.click(screen.getByRole('button', { name: /^Show all/ }))
  expect(payload.textContent).toContain('end')
})

test('a failed job is retried from the list', async () => {
  let items = [job(1, { status: 'failed', failure_reason: 'retries_exhausted', failure_count: 6 })]
  const { fetch } = serveJobs({
    [`GET ${API}/jobs`]: () => page(items)(),
    [`POST ${API}/jobs/${id(1)}/retry`]: () => {
      items = []
      return Response.json(job(1, { status: 'pending' }))
    },
  })
  open('/applications/a/failed')
  expect(await screen.findByText('Out of retries')).toBeTruthy()
  expect(jobRequests(fetch)[0]).toBe(`${API}/jobs?status=failed`)
  fireEvent.click(button(`Retry job ${id(1)}`))
  fireEvent.click(button('Retry job'))
  expect(await screen.findByRole('heading', { name: 'No failed jobs' })).toBeTruthy()
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})
