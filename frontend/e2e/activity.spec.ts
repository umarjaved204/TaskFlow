import { expect, test, type Locator, type Page } from '@playwright/test'
import { ADMIN, createClient, signIn } from './helpers'

type Ended = { completed: number; failed: number }

const table = (page: Page, name: string) => page.getByRole('table', { name, exact: true })

const bottom = (element: Locator) =>
  element.evaluate((found) => found.getBoundingClientRect().bottom)

test('the overview and the analytics follow jobs as they run', async ({ page }) => {
  await signIn(page)
  const { submit } = await createClient(page)
  const before: Ended = await (await page.request.get(`${ADMIN}/overview`)).json()
  await submit('sleep', { payload: { seconds: 6 } })
  const slots = page.getByText(/^\d+ of \d+$/)
  await expect(slots).toHaveText(/^[1-9]\d* of [1-9]\d*$/, { timeout: 15_000 })

  await submit('fail', { max_retries: 0 })
  // Another test may have left jobs behind, so the numbers can grow by more.
  await expect
    .poll(
      async () => {
        const now: Ended = await (await page.request.get(`${ADMIN}/overview`)).json()
        return now.completed > before.completed && now.failed > before.failed
      },
      { timeout: 20_000 },
    )
    .toBe(true)

  await page.getByRole('link', { name: 'Analytics' }).click()
  await page.getByLabel('Period').selectOption('Last hour')
  await expect(page).toHaveURL('/analytics?period=hour')
  await page.getByText('Show as a table').first().click()
  const rows = table(page, 'Runs').getByRole('row')
  await expect(rows).toHaveCount(13)
  await expect(rows.last()).toContainText('%')

  const chart = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Runs' }) })
  await chart.locator('[data-bucket="11"]').hover()
  await expect(chart.getByRole('listitem', { includeHidden: true }).first()).toHaveText(
    /^Completed[1-9]/,
  )
  // Every column stands on the axis.
  for (const bucket of await page.locator('[data-bucket="11"]').all()) {
    expect(await bottom(bucket.locator('div').first())).toBeCloseTo(await bottom(bucket), 0)
  }
})

test('these screens fit on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await signIn(page)
  for (const path of ['/', '/analytics?period=hour', '/analytics', '/analytics?period=week']) {
    await page.goto(path)
    await expect(page.getByText(path === '/' ? 'Live workers' : 'Median waiting time')).toBeVisible()
    for (const summary of await page.getByText('Show as a table').all()) await summary.click()
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow, path).toBe(0)
  }
})
