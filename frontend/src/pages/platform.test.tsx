import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import { queryClient, type ApiKey, type AuditRecord, type Worker } from '../api'
import { app, open, refresh, refuse, serve } from '../testing'

const API = '/api/admin/v1'
const KEYS = `${API}/applications/a/keys`
const SECRET = 'tf_0123456789ab_the-secret-part'

const page = (items: object[]) => Response.json({ items, next_cursor: null })
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })

function key(values: Partial<ApiKey> = {}): ApiKey {
  return {
    name: 'laptop',
    prefix: '0123456789ab',
    created_at: '2026-01-01T00:00:00Z',
    expires_at: null,
    revoked_at: null,
    ...values,
  }
}

function worker(values: Partial<Worker> = {}): Worker {
  return {
    id: 'w1',
    host: 'host-1',
    queues: null,
    state: 'active',
    busy: 0,
    slots: 4,
    jobs: [],
    started_at: '2026-01-01T00:00:00Z',
    last_seen_at: '2026-01-01T00:00:00Z',
    ...values,
  }
}

function record(values: Partial<AuditRecord> = {}): AuditRecord {
  return {
    id: 'r1',
    actor: 'admin',
    action: 'queue.update',
    target: 'queue:emails',
    application: 'a-app',
    settings: null,
    created_at: '2026-01-01T00:00:00Z',
    ...values,
  }
}

test('a new key is shown once, and is nowhere after leaving the page', async () => {
  const { fetch } = serve([app('a')], {
    [`GET ${KEYS}`]: () => page([key()]),
    [`POST ${KEYS}`]: () => Response.json({ key: SECRET }, { status: 201 }),
  })
  const writeText = vi.fn(() => Promise.resolve())
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
  const router = open('/applications/a')
  await screen.findByRole('table', { name: 'API keys' })
  press('New key')
  type('Name', 'laptop')
  type('Expires after days', '30')
  press('Create key')
  expect(await screen.findByText(SECRET)).toBeTruthy()
  const sent = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
  expect(sent?.[1]?.body).toBe('{"name":"laptop","expires_in_days":30}')
  press('Copy key')
  expect(await screen.findByText('Copied.')).toBeTruthy()
  expect(writeText).toHaveBeenCalledWith(SECRET)

  fireEvent.click(screen.getAllByRole('link', { name: 'Workers' })[0] as HTMLElement)
  await waitFor(() => expect(router.state.location.pathname).toBe('/workers'))
  await router.navigate(-1)
  await screen.findByRole('table', { name: 'API keys' })
  expect(document.body.textContent).not.toContain(SECRET)
  const cached = [
    ...queryClient.getQueryCache().getAll(),
    ...queryClient.getMutationCache().getAll(),
  ].map(({ state }) => state)
  expect(JSON.stringify([cached, { ...localStorage }, { ...sessionStorage }])).not.toContain(SECRET)
})

test('without a clipboard, it says to copy the key by hand', async () => {
  serve([app('a')], {
    [`GET ${KEYS}`]: () => page([]),
    [`POST ${KEYS}`]: () => Response.json({ key: SECRET }, { status: 201 }),
  })
  open('/applications/a')
  await screen.findByRole('heading', { name: 'No API keys yet' })
  press('New key')
  type('Name', 'laptop')
  press('Create key')
  await screen.findByText(SECRET)
  press('Copy key')
  expect(await screen.findByText(/did not allow it/)).toBeTruthy()
})

test('keys that are revoked or expired say so, and only the others can be revoked', async () => {
  let items = [
    key(),
    key({ name: 'old', prefix: 'aaaaaaaaaaaa', expires_at: '2026-01-02T00:00:00Z' }),
    key({ name: 'gone', prefix: 'bbbbbbbbbbbb', revoked_at: '2026-01-02T00:00:00Z' }),
  ]
  serve([app('a')], {
    [`GET ${KEYS}`]: () => page(items),
    [`POST ${KEYS}/0123456789ab/revoke`]: () => {
      items = [key({ revoked_at: '2026-01-03T00:00:00Z' })]
      return new Response(null, { status: 204 })
    },
  })
  open('/applications/a')
  const table = await screen.findByRole('table', { name: 'API keys' })
  const [, first, old, gone] = within(table).getAllByRole('row')
  expect(first?.textContent).toContain('Active')
  expect(old?.textContent).toContain('Expired')
  expect(gone?.textContent).toContain('Revoked')
  expect(within(gone as HTMLElement).queryByRole('button')).toBeNull()
  press('Revoke laptop (0123456789ab)')
  press('Revoke key')
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(screen.queryByRole('button', { name: /^Revoke/ })).toBeNull()
})

test('disabling an application says what stops, and asks first', async () => {
  const applications = [app('a')]
  const { fetch } = serve(applications, {
    [`POST ${API}/applications/a/disable`]: () => {
      applications[0] = app('a', '2026-01-02T00:00:00Z')
      return Response.json(applications[0])
    },
  })
  open('/applications')
  await screen.findByRole('table', { name: 'Applications' })
  press('Disable a-app')
  const text = screen.getByRole('dialog').textContent
  for (const part of ['keys are refused', 'none of its waiting jobs start', 'schedules create no'])
    expect(text).toContain(part)
  expect(fetch.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
  press('Disable application')
  expect(await screen.findByRole('button', { name: 'Enable a-app' })).toBeTruthy()
})

test('a new application opens, and a name that is taken is explained', async () => {
  const applications = [app('a')]
  let taken = true
  serve(applications, {
    [`GET ${API}/applications/b/keys`]: () => page([]),
    [`POST ${API}/applications`]: () => {
      if (taken) return refuse(409, 'An application with this name already exists.')
      applications.push(app('b'))
      return Response.json(app('b'), { status: 201 })
    },
  })
  const router = open('/applications')
  await screen.findByRole('table', { name: 'Applications' })
  press('New application')
  type('Name', 'b-app')
  press('Create application')
  expect((await screen.findByRole('alert')).textContent).toContain('already exists')
  taken = false
  press('Create application')
  expect(await screen.findByRole('heading', { name: 'b-app', level: 1 })).toBeTruthy()
  expect(router.state.location.pathname).toBe('/applications/b')
})

test('a worker shows its slots, links to its jobs, and changes without a reload', async () => {
  let items = [worker({ busy: 1, jobs: [{ id: 'job-1', application_id: 'b', task: 'hello' }] })]
  serve([app('a')], { [`GET ${API}/workers`]: () => page(items) })
  open('/workers')
  const table = await screen.findByRole('table', { name: 'Workers' })
  expect(table.textContent).toContain('1 of 4')
  within(table).getByRole('cell', { name: 'All' })
  const link = within(table).getByRole('link', { name: 'job-1' })
  expect(link.getAttribute('href')).toBe('/applications/b/jobs/job-1')
  items = [worker({ state: 'dead', queues: ['shop/emails', 'shop/reports'] })]
  await refresh()
  await waitFor(() => expect(table.textContent).toContain('Dead'))
  expect(table.textContent).toContain('0 of 4')
  const queues = within(table).getAllByRole('listitem').map((item) => item.textContent)
  expect(queues).toEqual(['shop/emails', 'shop/reports'])
})

test('the audit log is filtered by the application in the address', async () => {
  const { fetch } = serve([app('a')], {
    [`GET ${API}/audit`]: () => page([record({ settings: { concurrency_limit: null } })]),
  })
  const router = open('/audit')
  const table = await screen.findByRole('table', { name: 'Audit log' })
  expect(table.textContent).toContain('concurrency_limit: null')
  await screen.findByRole('option', { name: 'a-app', selected: false })
  fireEvent.change(screen.getByLabelText('Changes in'), { target: { value: 'a' } })
  await waitFor(() => expect(router.state.location.search).toBe('?application=a'))
  await waitFor(() =>
    expect(fetch.mock.calls.some(([url]) => url === `${API}/audit?application_id=a`)).toBe(true),
  )
})
