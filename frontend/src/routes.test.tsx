import { focusManager } from '@tanstack/react-query'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { queryClient } from './api'
import { app, open, READY, refresh, refuse, serve, SESSION } from './testing'

const picker = () => screen.getByRole<HTMLSelectElement>('combobox', { name: 'Application' })

afterEach(() => {
  focusManager.setFocused(undefined)
  vi.useRealTimers()
})

test('signing in opens the screen that was asked for', async () => {
  let signedIn = false
  const { fetch } = serve([app('a')], {
    'GET /api/admin/v1/session': () => refuse(401, 'Sign in first.'),
    'POST /api/admin/v1/session': () => {
      signedIn = true
      return Response.json(SESSION, { status: 201 })
    },
  })
  const router = open('/applications/a/queues')
  fireEvent.change(await screen.findByLabelText('Password'), { target: { value: 'secret' } })
  expect(signedIn).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('heading', { name: 'Queues', level: 1 })).toBeTruthy()
  expect(router.state.location.pathname).toBe('/applications/a/queues')
  const sent = fetch.mock.calls.find(([, init]) => init?.method === 'POST')
  expect(sent?.[1]?.body).toBe('{"password":"secret"}')
})

test('a refused sign-in says why', async () => {
  serve([], {
    'GET /api/admin/v1/session': () => refuse(401, 'Sign in first.'),
    'POST /api/admin/v1/session': () => refuse(429, 'Too many attempts.'),
  })
  open('/')
  const field = await screen.findByLabelText('Password')
  fireEvent.change(field, { target: { value: 'secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect((await screen.findByRole('alert')).textContent).toBe('Too many attempts.')
  expect(field.getAttribute('aria-invalid')).toBe('true')
})

test('a session that ends leads to sign-in and leaves no data behind', async () => {
  const { answers } = serve([app('a')])
  const router = open('/applications/a/jobs')
  await screen.findByRole('heading', { name: 'Jobs', level: 1 })
  answers['GET /api/admin/v1/applications'] = () => refuse(401, 'Sign in first.')
  await refresh()
  expect(await screen.findByLabelText('Password')).toBeTruthy()
  expect(router.state.location.pathname).toBe('/applications/a/jobs')
  expect(queryClient.getQueryData(['applications'])).toBeUndefined()
})

test('signing out sends the CSRF token, and says so if it fails', async () => {
  let status = 503
  const { fetch } = serve([app('a')], {
    'DELETE /api/admin/v1/session': () =>
      status === 204 ? new Response(null, { status }) : refuse(status, 'Not now.'),
  })
  open('/')
  fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))
  expect((await screen.findByRole('alert')).textContent).toBe('You are still signed in. Not now.')
  status = 204
  fireEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  expect(await screen.findByLabelText('Password')).toBeTruthy()
  const sent = fetch.mock.calls.find(([, init]) => init?.method === 'DELETE')
  expect(new Headers(sent?.[1]?.headers).get('X-CSRF-Token')).toBe('token-1')
})

test('the picker starts with the first application, by name', async () => {
  serve([app('b'), app('a')])
  const router = open('/jobs')
  await waitFor(() => expect(router.state.location.pathname).toBe('/applications/a/jobs'))
  expect(picker().value).toBe('a')
})

test('the picker prefers the application that was used last', async () => {
  localStorage.setItem('taskflow:application', 'b')
  serve([app('a'), app('b')])
  const router = open('/jobs')
  await waitFor(() => expect(router.state.location.pathname).toBe('/applications/b/jobs'))
})

test('the picker falls back to the first if the last one is gone', async () => {
  localStorage.setItem('taskflow:application', 'gone')
  serve([app('a')])
  open('/')
  await waitFor(() => expect(picker().value).toBe('a'))
})

test('an application in the address wins, and is remembered', async () => {
  localStorage.setItem('taskflow:application', 'a')
  serve([app('a'), app('b')])
  open('/applications/b/jobs')
  await waitFor(() => expect(picker().value).toBe('b'))
  expect(localStorage.getItem('taskflow:application')).toBe('b')
})

test('choosing an application keeps the screen', async () => {
  serve([app('a'), app('b')])
  const router = open('/applications/a/queues')
  await waitFor(() => expect(picker().value).toBe('a'))
  fireEvent.change(picker(), { target: { value: 'b' } })
  await waitFor(() => expect(router.state.location.pathname).toBe('/applications/b/queues'))
  expect(localStorage.getItem('taskflow:application')).toBe('b')
})

test('choosing one on a screen for all applications changes where the links lead', async () => {
  serve([app('a'), app('b')])
  const router = open('/workers')
  await waitFor(() => expect(picker().value).toBe('a'))
  fireEvent.change(picker(), { target: { value: 'b' } })
  const link = screen.getAllByRole('link', { name: 'Jobs' })[0]
  expect(link?.getAttribute('href')).toBe('/applications/b/jobs')
  expect(router.state.location.pathname).toBe('/workers')
})

test('a disabled application is marked and can be chosen', async () => {
  serve([app('a'), app('b', '2026-01-02T00:00:00Z')])
  open('/applications/a/jobs')
  const option = await screen.findByRole<HTMLOptionElement>('option', { name: 'b-app (disabled)' })
  expect(option.disabled).toBe(false)
  fireEvent.change(picker(), { target: { value: 'b' } })
  await waitFor(() => expect(picker().value).toBe('b'))
  expect(screen.getByText('This application is disabled.')).toBeTruthy()
})

test('without applications there is an empty state', async () => {
  serve([])
  open('/jobs')
  expect(await screen.findByRole('heading', { name: 'No applications yet' })).toBeTruthy()
  expect(picker().disabled).toBe(true)
  expect(picker().textContent).toBe('No applications')
  expect(screen.getByRole('navigation', { name: 'Breadcrumb' }).textContent).toContain('Jobs')
})

test('an unknown application is not replaced by another one', async () => {
  serve([app('a')])
  open('/applications/nope/jobs')
  expect(await screen.findByRole('heading', { name: 'Application not found' })).toBeTruthy()
  expect(picker().value).toBe('')
})

test('applications beyond the first page are listed too', async () => {
  serve([], {
    'GET /api/admin/v1/applications': (_, url) =>
      Response.json(
        url.includes('cursor=next')
          ? { items: [app('a')], next_cursor: null }
          : { items: [app('b')], next_cursor: 'next' },
      ),
  })
  open('/')
  await waitFor(() => expect(picker().textContent).toBe('a-appb-app'))
})

test('the overview says that Postgres is down when the API cannot check the session', async () => {
  serve([app('a')], {
    'GET /api/admin/v1/readiness': () =>
      refuse(503, 'Postgres is not reachable.'),
  })
  open('/')
  const postgres = await screen.findByRole('heading', { name: 'Postgres' })
  expect(postgres.parentElement?.textContent).toContain('Down')
  expect(screen.getByRole('heading', { name: 'Redis' }).parentElement?.textContent).toContain('Unknown')
})

test('if the API stops, the last data stays and is marked as out of date', async () => {
  const { answers } = serve([app('a')])
  open('/')
  await screen.findByRole('heading', { name: 'Postgres' })
  const works = answers['GET /api/admin/v1/readiness']
  answers['GET /api/admin/v1/readiness'] = () => Promise.reject(new TypeError('Failed to fetch'))
  await refresh()
  expect(await screen.findByText('Out of date.')).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Postgres' })).toBeTruthy()
  if (works) answers['GET /api/admin/v1/readiness'] = works
  await refresh()
  await waitFor(() => expect(screen.queryByText('Out of date.')).toBeNull())
})

test('if nothing was ever loaded, there is an error with a way to try again', async () => {
  const { answers } = serve([app('a')], {
    'GET /api/admin/v1/readiness': () => Promise.reject(new TypeError('Failed to fetch')),
  })
  open('/')
  expect((await screen.findByRole('alert')).textContent).toBe('The API is not reachable.')
  answers['GET /api/admin/v1/readiness'] = () => Response.json(READY)
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByRole('heading', { name: 'Postgres' })).toBeTruthy()
})

test('it polls every 2 seconds, but not while the tab is hidden', async () => {
  vi.useFakeTimers()
  const { fetch } = serve([app('a')])
  const polls = () => fetch.mock.calls.filter(([url]) => url === '/api/admin/v1/readiness').length
  open('/')
  await act(() => vi.advanceTimersByTimeAsync(100))
  expect(polls()).toBe(1)
  await act(() => vi.advanceTimersByTimeAsync(4000))
  expect(polls()).toBe(3)
  act(() => focusManager.setFocused(false))
  await act(() => vi.advanceTimersByTimeAsync(20_000))
  expect(polls()).toBe(3)
})
