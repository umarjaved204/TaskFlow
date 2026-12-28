import { expect, test } from '@playwright/test'
import { ADMIN, createClient, signIn, title } from './helpers'

test('all ten screens show the data of one application', async ({ page }) => {
  test.setTimeout(120_000)
  await signIn(page)
  const { id, name, submit, schedule, read } = await createClient(page)
  await schedule({ name: 'report', cron: '30 9 1 1 *' })
  const failed = await submit('fail', { max_retries: 0 })
  const sleeping = await submit('sleep', { payload: { seconds: 15 } })

  const open = async (screen: string) => {
    const navigation = page.getByRole('navigation', { name: 'Main' })
    await navigation.getByRole('link', { name: screen, exact: true }).click()
    await expect(title(page, screen)).toBeVisible()
  }
  const row = (table: string, text: string) =>
    page.getByRole('table', { name: table, exact: true }).getByRole('row').filter({ hasText: text })
  await page.getByRole('combobox', { name: 'Application' }).selectOption(id)

  // While the job runs. The overview has only totals, so it cannot show which job it counts.
  await open('Workers')
  await expect(row('Workers', sleeping.slice(-12))).toBeVisible({ timeout: 15_000 })
  await open('Overview')
  await expect(page.getByText(/^[1-9]\d* of [1-9]\d*$/)).toBeVisible()

  await open('Applications')
  await expect(row('Applications', name)).toContainText('Active')
  await open('Schedules')
  await expect(row('Schedules', 'report')).toBeVisible()
  await open('Jobs')
  await expect(row('Jobs', sleeping.slice(-12))).toContainText('Completed', { timeout: 30_000 })

  await open('Failed jobs')
  await row('Failed jobs', failed.slice(-12)).getByRole('link').click()
  await expect(title(page, 'Job')).toBeVisible()
  await expect(page.getByText('This example always fails.').first()).toBeVisible()
  await page.getByRole('button', { name: 'Retry job' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Retry job' }).click()
  await expect(page.getByRole('heading', { name: 'Attempt 2' })).toBeVisible({ timeout: 15_000 })
  expect((await read(`/jobs/${failed}/attempts`)).items).toHaveLength(2)

  await open('Queues')
  await page.getByRole('button', { name: 'Pause emails' }).click()
  await page.getByRole('button', { name: 'Pause queue' }).click()
  await expect(row('Queues', 'emails')).toContainText('Paused')
  expect((await read('/queues/emails')).paused_at).not.toBeNull()

  // Totals again. The last row is the hour that ends now.
  await open('Analytics')
  await page.getByText('Show as a table').first().click()
  await expect(page.getByRole('table', { name: 'Runs' }).getByRole('row').last()).toContainText('%')

  await open('Audit log')
  await page.getByLabel('Changes in').selectOption(name)
  // The rows of other applications stay until the new ones arrive.
  const records = row('Audit log', name)
  await expect(records.filter({ hasText: 'queue.pause' })).toContainText('admin')
  await expect(records.filter({ hasText: 'job.retry' })).toContainText(failed)

  const cookies = await page.context().cookies()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByLabel('Password')).toBeVisible()
  await page.context().addCookies(cookies)
  expect((await page.request.get(`${ADMIN}/overview`)).status()).toBe(401)
})
