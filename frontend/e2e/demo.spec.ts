import { expect, test } from '@playwright/test'
import { ADMIN, createClient, signIn, title } from './helpers'

// Needs a stack with TASKFLOW_DEMO=true. An address can start 10 demos in 15 minutes.
test('a visitor sees every screen of the demo, and can change nothing', async ({ page, browser }) => {
  test.setTimeout(90_000)
  await signIn(page)
  const { id, name, submit, schedule } = await createClient(page)
  await schedule({ name: 'report', cron: '30 9 1 1 *' })
  const failed = await submit('fail', { max_retries: 0 })

  const visitor = await (await browser.newContext()).newPage()
  const problems: string[] = []
  visitor.on('response', (response) => {
    if (response.status() >= 400) problems.push(`${response.status()} ${response.url()}`)
  })
  await visitor.goto('/')
  await visitor.getByRole('button', { name: 'View demo' }).click()
  await expect(title(visitor, 'Overview')).toBeVisible()
  expect(problems.filter((problem) => !problem.endsWith('/session'))).toEqual([])
  problems.length = 0 // before the demo, there was no session
  await visitor.getByRole('combobox', { name: 'Application' }).selectOption(id)

  const main = visitor.getByRole('main')
  const navigation = visitor.getByRole('navigation', { name: 'Main' })
  const screens = ['Overview', 'Analytics', 'Workers', 'Applications', 'Jobs', 'Failed jobs', 'Queues', 'Schedules']
  await expect(navigation.getByRole('listitem')).toHaveCount(screens.length)
  for (const screen of screens) {
    await navigation.getByRole('link', { name: screen, exact: true }).click()
    await expect(title(visitor, screen)).toBeVisible()
    await expect(main.getByText('Read-only demo.')).toBeVisible()
    await expect(main.getByRole('status').filter({ hasText: 'Loading' })).toHaveCount(0)
    // Only for finding things: open a job, turn a page, choose a period.
    const buttons = await main.getByRole('button').allInnerTexts()
    expect(buttons.filter((text) => !['Open', 'Newer', 'Newest', 'Older'].includes(text))).toEqual([])
  }
  await visitor.goto(`/applications/${id}`)
  await expect(main.getByText('The demo does not show API keys')).toBeVisible()
  await visitor.goto(`/applications/${id}/jobs/${failed}`)
  await expect(main.getByText('This example always fails.').first()).toBeVisible({ timeout: 15_000 })
  await expect(main.getByRole('button')).toHaveCount(0)
  expect(problems).toEqual([])

  // Past the dashboard, with everything that a changing request needs.
  const { csrf_token } = await (await visitor.request.get(`${ADMIN}/session`)).json()
  const headers = { Origin: new URL(visitor.url()).origin, 'X-CSRF-Token': csrf_token }
  const refused = await visitor.request.post(`${ADMIN}/applications/${id}/disable`, { headers })
  expect(refused.status()).toBe(403)
  for (const path of ['/audit', `/applications/${id}/keys`]) {
    expect((await visitor.request.get(`${ADMIN}${path}`)).status()).toBe(403)
  }
  await page.goto('/applications')
  await expect(page.getByRole('row').filter({ hasText: name })).toContainText('Active')

  await visitor.getByRole('button', { name: 'Sign out' }).click()
  await expect(visitor.getByRole('button', { name: 'View demo' })).toBeVisible()
})
