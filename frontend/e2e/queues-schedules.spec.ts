import { expect, test } from '@playwright/test'
import { ADMIN, createClient, signIn, title } from './helpers'

test('a queue is edited, paused and resumed, and the API confirms it', async ({ page }) => {
  test.setTimeout(60_000)
  await signIn(page)
  const { id, submit } = await createClient(page)
  const read = async () =>
    (await page.request.get(`${ADMIN}/applications/${id}/queues/emails`)).json()
  await page.goto(`/applications/${id}/queues`)
  const row = page.getByRole('row').filter({ hasText: 'emails' })

  await page.getByRole('button', { name: 'Edit emails' }).click()
  const limit = page.getByLabel('Jobs running at once')
  await limit.fill('0')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('alert')).toContainText('greater than or equal to 1')
  await expect(limit).toHaveAttribute('aria-invalid', 'true')
  await limit.fill('1')
  await page.waitForTimeout(2500) // longer than a poll
  await expect(limit).toHaveValue('1')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(row).toContainText('0 of 1')
  expect((await read()).concurrency_limit).toBe(1)

  // One runs and two wait.
  for (let n = 0; n < 3; n++) await submit('sleep', { payload: { seconds: 5 } })
  await expect(row).toContainText('1 of 1', { timeout: 15_000 })
  await expect(row.getByRole('cell').nth(2)).toHaveText('2')

  await page.getByRole('button', { name: 'Pause emails' }).click()
  await page.getByRole('button', { name: 'Pause queue' }).click()
  await expect(row).toContainText('Paused')
  expect((await read()).paused_at).not.toBeNull()
  await expect(row).toContainText('0 of 1', { timeout: 15_000 })

  await page.getByRole('button', { name: 'Edit emails' }).click()
  await limit.fill('')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('dialog', { name: 'Edit emails' })).toBeHidden()
  expect((await read()).concurrency_limit).toBeNull()

  await page.getByRole('button', { name: 'Resume emails' }).click()
  await page.getByRole('button', { name: 'Resume queue' }).click()
  await expect(row).toContainText('Active')
  expect((await read()).paused_at).toBeNull()
})

test('a schedule is paused, resumed and deleted, and its times are in both timezones', async ({
  page,
}) => {
  await signIn(page)
  const { id, schedule } = await createClient(page)
  await schedule({ name: 'report', cron: '30 9 * * *', timezone: 'Pacific/Kiritimati' })
  await page.goto(`/applications/${id}/schedules`)
  const row = page.getByRole('row').filter({ hasText: 'report' })
  await expect(row).toContainText('9:30:00')
  await expect(row).toContainText('your time')

  await page.getByRole('button', { name: 'Pause report' }).click()
  await page.getByRole('button', { name: 'Pause schedule' }).click()
  await expect(row).toContainText('None while paused')
  await page.getByRole('button', { name: 'Resume report' }).click()
  await page.getByRole('button', { name: 'Resume schedule' }).click()
  await expect(row).toContainText('9:30:00')

  await page.getByRole('button', { name: 'Delete report' }).click()
  await expect(page.getByRole('dialog')).toContainText('The jobs it has created stay')
  await page.getByRole('button', { name: 'Delete schedule' }).click()
  await expect(page.getByRole('heading', { name: 'No schedules yet' })).toBeVisible()
  const { items } = await (
    await page.request.get(`${ADMIN}/applications/${id}/schedules`)
  ).json()
  expect(items).toEqual([])
})

test('the queue and schedule screens fit on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await signIn(page)
  const { id, schedule } = await createClient(page)
  await schedule({ name: 'report', cron: '30 9 * * MON-FRI', timezone: 'Europe/Berlin' })
  for (const [path, name] of [
    ['queues', 'Queues'],
    ['schedules', 'Schedules'],
  ] as const) {
    await page.goto(`/applications/${id}/${path}`)
    await expect(title(page, name)).toBeVisible()
    await expect(page.getByRole('button', { name: /^Pause/ })).toBeVisible()
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow, name).toBe(0)
  }
  // The whole form can be reached on a small screen.
  await page.goto(`/applications/${id}/queues`)
  await page.getByRole('button', { name: 'Edit emails' }).click()
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('dialog')).toBeHidden()
})
