import { randomUUID } from 'node:crypto'
import { expect, type Page } from '@playwright/test'

export const PASSWORD = process.env.TASKFLOW_ADMIN_PASSWORD ?? ''
if (!PASSWORD) throw new Error('Set TASKFLOW_ADMIN_PASSWORD to the password of the running stack')
export const ADMIN = '/api/admin/v1'

export const title = (page: Page, name: string) =>
  page.getByRole('heading', { name, level: 1, exact: true })

export async function signIn(page: Page, path = '/') {
  await page.goto(path)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
}

/** Changes something through the admin API, with the session of the page. */
export async function post(page: Page, path: string, data?: object) {
  const { csrf_token } = await (await page.request.get(`${ADMIN}/session`)).json()
  const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': csrf_token }
  const response = await page.request.post(`${ADMIN}${path}`, { data, headers })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}

export async function createApplication(page: Page): Promise<{ id: string; name: string }> {
  return post(page, '/applications', { name: `browser-${randomUUID()}` })
}

/**
 * Creates an application with a queue. Its submit function returns the ID of the new job, and read
 * asks the API that clients use, with a key.
 */
export async function createClient(page: Page) {
  const { id, name } = await createApplication(page)
  const { key } = await post(page, `/applications/${id}/keys`, { name: 'browser' })
  const headers = { Authorization: `Bearer ${key}` }
  const read = async (path: string) =>
    (await page.request.get(`/api/v1${path}`, { headers })).json()
  async function send(path: string, data: object) {
    const response = await page.request.post(`/api/v1${path}`, { data, headers })
    expect(response.ok(), await response.text()).toBe(true)
    return response.json()
  }
  await send('/queues', { name: 'emails' })
  const submit = async (task: string, values: object = {}): Promise<string> =>
    (await send('/jobs', { queue: 'emails', task, ...values })).id
  const schedule = (values: object) =>
    send('/schedules', { queue: 'emails', task: 'hello', ...values })
  return { id, name, submit, schedule, read }
}
