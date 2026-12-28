import { expect, test } from '@playwright/test'
import { createClient, signIn, title } from './helpers'

test('a job page follows its job to the end without a reload', async ({ page }) => {
  await signIn(page)
  const { id, submit } = await createClient(page)
  const job = await submit('sleep', { payload: { seconds: 4 } })
  await page.goto(`/applications/${id}/jobs`)
  await page.getByLabel('Job ID').fill(job)
  await page.keyboard.press('Enter')
  const state = page.getByRole('main').getByRole('status')
  await expect(state).toHaveText('Running', { timeout: 15_000 })
  await expect(page.getByText('No result yet.')).toBeVisible()
  await expect(state).toHaveText('Completed', { timeout: 15_000 })
  await expect(page.getByRole('region', { name: 'Result' })).toContainText('"slept": 4')
  await expect(page.getByRole('listitem').filter({ hasText: 'Attempt 1' })).toContainText('Ran for')
})

test('a cancelled running job says that it is stopping until it has ended', async ({ page }) => {
  test.setTimeout(60_000)
  await signIn(page)
  const { id, submit } = await createClient(page)
  await page.goto(`/applications/${id}/jobs/${await submit('sleep', { payload: { seconds: 60 } })}`)
  const state = page.getByRole('main').getByRole('status')
  await expect(state).toHaveText('Running', { timeout: 15_000 })
  await page.getByRole('button', { name: 'Cancel job' }).click()
  const dialog = page.getByRole('dialog', { name: 'Cancel this job?' })
  await expect(dialog.getByRole('button', { name: 'Keep job' })).toBeFocused()
  await dialog.getByRole('button', { name: 'Cancel job' }).click()
  await expect(state).toHaveText('Stopping')
  await expect(dialog).toBeHidden()
  await expect(state).toHaveText('Cancelled', { timeout: 20_000 })
})

test('a failed job shows its error and is retried', async ({ page }) => {
  await signIn(page)
  const { id, submit } = await createClient(page)
  const job = await submit('fail', { max_retries: 0 })
  await page.goto(`/applications/${id}/failed`)
  const row = page.getByRole('row').filter({ hasText: job.slice(-12) })
  await expect(row).toContainText('Out of retries', { timeout: 15_000 })
  await row.getByRole('button', { name: 'Retry' }).click()
  await page.getByRole('button', { name: 'Retry job', exact: true }).click()
  await expect(page.getByRole('dialog', { name: 'Retry this job?' })).toBeHidden()

  await page.goto(`/applications/${id}/jobs/${job}`)
  await expect(page.getByRole('heading', { name: 'Attempt 2' })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('This example always fails.').first()).toBeVisible()
})

test('filters and position survive a reload', async ({ page }) => {
  await signIn(page)
  const { id, submit } = await createClient(page)
  const run_at = new Date(Date.now() + 86_400_000).toISOString()
  const jobs: string[] = []
  for (let n = 0; n < 51; n++) jobs.push(await submit('hello', { run_at }))
  await page.goto(`/applications/${id}/jobs`)
  await page.getByLabel('State').selectOption('Scheduled')
  await page.getByRole('button', { name: 'Older' }).click()
  const oldest = page.getByRole('link', { name: jobs[0]?.slice(-12) })
  await expect(oldest).toBeVisible()
  await expect(page.getByRole('row')).toHaveCount(2)
  await page.reload()
  await expect(oldest).toBeVisible()
  await expect(page.getByLabel('State')).toHaveValue('scheduled')
  await page.getByRole('button', { name: 'Newer' }).click()
  await expect(page.getByRole('row')).toHaveCount(51)
  await page.getByLabel('State').selectOption('Running')
  await expect(page.getByRole('heading', { name: 'No matching jobs' })).toBeVisible()
})

test('a 256 KB payload does not freeze the page, and HTML in it does not run', async ({ page }) => {
  await signIn(page)
  const { id, submit } = await createClient(page)
  // Many short items make the most lines, which is the slowest to show.
  const payload = ['<img src=x onerror="document.title=1">', ...Array(120_000).fill(1)]
  const run_at = new Date(Date.now() + 86_400_000).toISOString()
  await page.goto(`/applications/${id}/jobs/${await submit('hello', { payload, run_at })}`)
  await expect(page.getByRole('region', { name: 'Payload' })).toContainText('<img src=x')
  await expect(page.locator('main img')).toHaveCount(0)

  // The longest time that the page did not respond, over showing all of it and a few polls.
  const longest = page.evaluate(async () => {
    let worst = 0
    let last = performance.now()
    const end = last + 7000
    while (last < end) {
      await new Promise((resolve) => setTimeout(resolve, 10))
      const now = performance.now()
      worst = Math.max(worst, now - last)
      last = now
    }
    return worst
  })
  await page.getByRole('button', { name: /^Show all/ }).click()
  const worst = await longest
  expect(worst).toBeLessThan(1000)
})

test('the job screens fit on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await signIn(page)
  const { id, submit } = await createClient(page)
  const job = await submit('fail', { max_retries: 0 })
  for (const [path, name] of [
    ['failed', 'Failed jobs'],
    ['jobs', 'Jobs'],
    [`jobs/${job}`, 'Job'],
  ] as const) {
    await page.goto(`/applications/${id}/${path}`)
    await expect(title(page, name)).toBeVisible()
    await expect(page.getByText(/Out of retries|Failed$/).last()).toBeVisible({ timeout: 15_000 })
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow, name).toBe(0)
  }
})
