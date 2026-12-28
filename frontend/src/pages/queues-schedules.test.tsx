import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, test } from 'vitest'
import type { Queue, Schedule } from '../api'
import { app, open, refresh, serve, type Handler } from '../testing'

const API = '/api/admin/v1/applications/a'
const PATCH = `PATCH ${API}/queues/emails`

function queue(values: Partial<Queue> = {}): Queue {
  return {
    name: 'emails',
    default_timeout_seconds: 300,
    max_retries: 5,
    retry_initial_delay_seconds: 5,
    retry_multiplier: 2,
    retry_max_delay_seconds: 900,
    concurrency_limit: 3,
    paused_at: null,
    waiting: 1200,
    running: 2,
    ...values,
  }
}

function schedule(values: Partial<Schedule> = {}): Schedule {
  return {
    name: 'report',
    cron: '30 9 * * MON-FRI',
    timezone: 'Asia/Tokyo',
    queue: 'emails',
    task: 'hello',
    next_run_at: '2026-01-01T00:30:00Z',
    paused_at: null,
    ...values,
  }
}

function openWith(kind: 'queues' | 'schedules', items: object[], more: Record<string, Handler> = {}) {
  const current = { items }
  const served = serve([app('a')], {
    [`GET ${API}/${kind}`]: () => Response.json({ items: current.items }),
    ...more,
  })
  open(`/applications/a/${kind}`)
  const sent = () => served.fetch.mock.calls.filter(([, init]) => (init?.method ?? 'GET') !== 'GET')
  return { current, sent }
}

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
const closed = () => waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

test('a queue shows its jobs against its limit', async () => {
  openWith('queues', [queue(), queue({ name: 'free', concurrency_limit: null, running: 7 })])
  const table = await screen.findByRole('table', { name: 'Queues' })
  const [, first, second] = within(table).getAllByRole('row')
  expect(first?.textContent).toContain('1,200')
  expect(first?.textContent).toContain('2 of 3')
  expect(first?.textContent).toContain('5 s × 2, up to 15 min')
  expect(second?.textContent).not.toContain(' of ')
})

test('the form sends only what was edited, and polling does not touch it', async () => {
  const { current, sent } = openWith('queues', [queue()], { [PATCH]: () => Response.json(queue()) })
  await screen.findByRole('table')
  press('Edit emails')
  type('Retries', '7')
  current.items = [queue({ max_retries: 1, default_timeout_seconds: 60 })]
  await refresh()
  await screen.findByText('1 min')
  expect(screen.getByLabelText<HTMLInputElement>('Retries').value).toBe('7')
  expect(screen.getByLabelText<HTMLInputElement>('Timeout in seconds').value).toBe('300')
  press('Save')
  await closed()
  expect(sent().map(([, init]) => init?.body)).toEqual(['{"max_retries":7}'])
})

test('clearing the limit sends null', async () => {
  const { sent } = openWith('queues', [queue()], { [PATCH]: () => Response.json(queue()) })
  await screen.findByRole('table')
  press('Edit emails')
  type('Jobs running at once', '')
  press('Save')
  await closed()
  expect(sent().map(([, init]) => init?.body)).toEqual(['{"concurrency_limit":null}'])
})

test('a limit that is not a number is not taken for no limit', async () => {
  const { sent } = openWith('queues', [queue()], { [PATCH]: () => Response.json(queue()) })
  await screen.findByRole('table')
  press('Edit emails')
  type('Jobs running at once', '1e999')
  press('Save')
  await closed()
  expect(sent().map(([, init]) => init?.body)).toEqual(['{"concurrency_limit":"1e999"}'])
})

test('saving without a change sends nothing', async () => {
  const { sent } = openWith('queues', [queue()])
  await screen.findByRole('table')
  press('Edit emails')
  press('Save')
  await closed()
  expect(sent()).toEqual([])
})

test('validation messages are beside their fields, and the form keeps its values', async () => {
  const details = [{ field: 'body.max_retries', message: 'Input should be at most 20' }]
  openWith('queues', [queue()], {
    [PATCH]: () =>
      Response.json(
        { error: { code: 'validation_failed', message: 'The request is not valid.', details } },
        { status: 422 },
      ),
  })
  await screen.findByRole('table')
  press('Edit emails')
  type('Retries', '21')
  press('Save')
  expect((await screen.findByRole('alert')).textContent).toBe('Input should be at most 20')
  const field = screen.getByLabelText<HTMLInputElement>('Retries')
  expect(field.getAttribute('aria-invalid')).toBe('true')
  expect(field.value).toBe('21')
  expect(screen.getByLabelText('Timeout in seconds').getAttribute('aria-invalid')).toBe('false')
})

test('pausing a queue asks first', async () => {
  const { current, sent } = openWith('queues', [queue()], {
    [`POST ${API}/queues/emails/pause`]: () => {
      current.items = [queue({ paused_at: '2026-01-01T00:00:00Z' })]
      return Response.json(current.items[0])
    },
  })
  await screen.findByRole('table')
  press('Pause emails')
  expect(sent()).toEqual([])
  press('Pause queue')
  await closed()
  expect(screen.getByRole('button', { name: 'Resume emails' })).toBeTruthy()
})

test('the next run is shown in the timezone of the schedule and in yours', async () => {
  openWith('schedules', [
    schedule(),
    schedule({ name: 'odd', timezone: 'Factory' }),
    schedule({ name: 'off', next_run_at: null, paused_at: '2026-01-01T00:00:00Z' }),
  ])
  const table = await screen.findByRole('table', { name: 'Schedules' })
  const [, first, odd, off] = within(table).getAllByRole('row')
  expect(first?.textContent).toContain('9:30:00')
  expect(first?.textContent).toMatch(/your time/)
  expect(odd?.textContent).toMatch(/your time/)
  expect(off?.textContent).toContain('None while paused')
})

test('deleting a schedule asks first and says that its jobs stay', async () => {
  const { current, sent } = openWith('schedules', [schedule()], {
    [`DELETE ${API}/schedules/report`]: () => {
      current.items = []
      return new Response(null, { status: 204 })
    },
  })
  await screen.findByRole('table')
  press('Delete report')
  expect(screen.getByRole('dialog').textContent).toContain('The jobs it has created stay')
  expect(sent()).toEqual([])
  press('Delete schedule')
  expect(await screen.findByRole('heading', { name: 'No schedules yet' })).toBeTruthy()
  await closed()
})
