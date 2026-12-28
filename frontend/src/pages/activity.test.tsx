import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, test } from 'vitest'
import type { Bucket, Stats } from '../api'
import { app, open, OVERVIEW, refresh, refuse, serve } from '../testing'

const ANALYTICS = 'GET /api/admin/v1/analytics'
const NOTHING: Stats = {
  completed: 0,
  failed: 0,
  waiting_median: null,
  waiting_p95: null,
  running_median: null,
  running_p95: null,
}
const BUSY: Stats = {
  completed: 3,
  failed: 1,
  waiting_median: 0.25,
  waiting_p95: 2,
  running_median: 5,
  running_p95: 90,
}

function buckets(...stats: Stats[]): Bucket[] {
  return stats.map((values, index) => ({
    start: `2026-01-01T0${index}:00:00Z`,
    end: `2026-01-01T0${index + 1}:00:00Z`,
    ...values,
  }))
}

const tile = (label: string) => screen.getByText(label, { selector: 'dt' }).parentElement?.textContent
const cells = (table: string) =>
  within(screen.getByRole('table', { name: table, hidden: true }))
    .getAllByRole('row', { hidden: true })
    .slice(1)
    .map((row) => [...row.querySelectorAll('td')].slice(1).map((cell) => cell.textContent))

test('the overview shows workers, slots, the last hour and unfinished jobs', async () => {
  serve([app('a')], {
    'GET /api/admin/v1/overview': () =>
      Response.json({
        unfinished: { ...OVERVIEW.unfinished, retrying: 7 },
        completed: 9,
        failed: 1,
        workers: 2,
        busy: 3,
        slots: 8,
      }),
  })
  open('/')
  expect(await screen.findByText('3 of 8')).toBeTruthy()
  expect(tile('Live workers')).toContain('2')
  expect(tile('Failed runs')).toContain('Failure rate: 10%')
  expect(screen.getByText('Retrying').closest('div')?.textContent).toBe('Retrying7')
  expect(screen.getByText('Queued').closest('div')?.textContent).toBe('Queued0')
})

test('the services are shown even if the numbers cannot be loaded', async () => {
  const { answers } = serve([app('a')])
  open('/')
  await screen.findByText('0 of 4')
  answers['GET /api/admin/v1/overview'] = () => refuse(500, 'Broken.')
  await refresh()
  expect(await screen.findByText('Out of date.')).toBeTruthy()
  expect(screen.getByText('0 of 4')).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Postgres' })).toBeTruthy()
})

test('analytics show each number in a table, with zeros but no invented times', async () => {
  serve([app('a')], {
    [ANALYTICS]: () => Response.json({ total: BUSY, buckets: buckets(NOTHING, BUSY) }),
  })
  open('/analytics')
  await screen.findByRole('heading', { name: 'Runs' })
  expect(tile('Failure rate')).toContain('25%')
  expect(tile('Median running time')).toContain('95% within 1 min 30 s')
  expect(cells('Runs')).toEqual([
    ['0', '0', '–'],
    ['3', '1', '25%'],
  ])
  expect(cells('Waiting and running time')).toEqual([
    ['–', '–', '–', '–'],
    ['250 ms', '2 s', '5 s', '1 min 30 s'],
  ])
})

test('pointing at a column shows its numbers', async () => {
  serve([app('a')], {
    [ANALYTICS]: () => Response.json({ total: BUSY, buckets: buckets(NOTHING, BUSY) }),
  })
  open('/analytics')
  const section = (await screen.findByRole('heading', { name: 'Runs' })).parentElement as HTMLElement
  const legend = () => [...section.querySelectorAll('li')].map((item) => item.textContent)
  expect(legend()).toEqual(['Completed', 'Failed'])
  fireEvent.pointerEnter(section.querySelector('[data-bucket="1"]') as Element)
  expect(legend()).toEqual(['Completed3', 'Failed1'])
})

test('the period is in the address', async () => {
  const { fetch } = serve([app('a')], {
    [ANALYTICS]: () => Response.json({ total: NOTHING, buckets: buckets(NOTHING) }),
  })
  const router = open('/analytics?period=hour')
  const select = await screen.findByRole<HTMLSelectElement>('combobox', { name: 'Period' })
  expect(select.value).toBe('hour')
  await screen.findByRole('heading', { name: 'Runs' })
  fireEvent.change(select, { target: { value: 'week' } })
  await waitFor(() => expect(router.state.location.search).toBe('?period=week'))
  await waitFor(() =>
    expect(fetch.mock.calls.map(([url]) => url)).toContain('/api/admin/v1/analytics?period=week'),
  )
})

test('analytics that take too long say so', async () => {
  serve([app('a')], {
    [ANALYTICS]: () => refuse(503, 'The analytics took too long to work out.'),
  })
  open('/analytics')
  expect((await screen.findByRole('alert')).textContent).toBe(
    'The analytics took too long to work out.',
  )
})
