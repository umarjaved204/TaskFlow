import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { createClient, signIn, title } from './helpers'

test('an application and its key are created, used, revoked and disabled', async ({ page }) => {
  await signIn(page)
  const name = `browser-${randomUUID()}`
  await page.goto('/applications')
  await page.getByRole('button', { name: 'New application' }).click()
  await page.getByLabel('Name').fill(name)
  await page.keyboard.press('Enter')
  await expect(title(page, name)).toBeVisible()

  await page.getByRole('button', { name: 'New key' }).click()
  await page.getByLabel('Name').fill('laptop')
  await page.getByLabel('Expires after days').fill('0')
  await page.getByRole('button', { name: 'Create key' }).click()
  await expect(page.getByRole('alert')).toContainText('greater than or equal to 1')
  await page.getByLabel('Expires after days').fill('')
  await page.getByRole('button', { name: 'Create key' }).click()
  const key = await page.getByRole('region', { name: 'New key' }).locator('code').innerText()
  const status = async () =>
    (
      await page.request.get('/api/v1/queues', { headers: { Authorization: `Bearer ${key}` } })
    ).status()
  expect(await status()).toBe(200)

  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.getByRole('button', { name: 'Copy key' }).click()
  await expect(page.getByText('Copied.')).toBeVisible()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(key)

  await page.getByRole('link', { name: 'Workers' }).click()
  await expect(title(page, 'Workers')).toBeVisible()
  await page.goBack()
  await expect(page.getByRole('table', { name: 'API keys' })).toBeVisible()
  await expect(page.getByText(key)).toHaveCount(0)
  expect(JSON.stringify(await page.context().storageState())).not.toContain(key)

  await page.getByRole('button', { name: 'Disable application' }).click()
  const dialog = page.getByRole('dialog', { name: `Disable ${name}?` })
  await expect(dialog).toContainText('its API keys are refused')
  await dialog.getByRole('button', { name: 'Disable application' }).click()
  await expect(page.getByText('This application is disabled.')).toBeVisible()
  expect(await status()).toBe(401)
  await page.getByRole('button', { name: 'Enable application' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Enable application' }).click()
  await expect(page.getByText('This application is disabled.')).toBeHidden()
  expect(await status()).toBe(200)

  await page.getByRole('button', { name: /^Revoke laptop/ }).click()
  await page.getByRole('button', { name: 'Revoke key' }).click()
  await expect(page.getByRole('table', { name: 'API keys' })).toContainText('Revoked')
  expect(await status()).toBe(401)

  await page.goto('/audit')
  await page.getByLabel('Changes in').selectOption(name)
  const log = page.getByRole('table', { name: 'Audit log' })
  await expect(log.getByRole('row')).toHaveCount(6)
  await expect(log.getByRole('row').nth(1)).toContainText('api_key.revoke')
  await expect(log.getByRole('row').last()).toContainText('application.create')
})

test('a worker shows its running job, and is dead after it was killed', async ({ page }) => {
  test.setTimeout(120_000)
  const docker = (...args: string[]) => execFileSync('docker', args, { encoding: 'utf8' }).trim()
  await signIn(page)
  await page.goto('/workers')
  const { submit } = await createClient(page)
  const job = page.getByRole('link', { name: (await submit('sleep', { payload: { seconds: 5 } })).slice(-12) })
  const busy = page.getByRole('row').filter({ has: job })
  await expect(busy).toContainText(/[1-9]\d* of \d+/, { timeout: 15_000 })
  await expect(job).toHaveCount(0, { timeout: 15_000 })

  // One of its own, so that the others are left alone. Its host name is its container ID.
  const limited = ['--env', 'TASKFLOW_WORKER_QUEUES=nobody/nothing']
  const container = docker('compose', 'run', '--detach', '--rm', '--no-deps', ...limited, 'worker')
  try {
    const host = docker('inspect', '--format', '{{.Config.Hostname}}', container)
    const row = page.getByRole('row').filter({ hasText: host })
    await expect(row).toContainText('Active', { timeout: 30_000 })
    await expect(row).toContainText('0 of 4')
    await expect(row).toContainText('nobody/nothing')
    docker('kill', container)
    await expect(row).toContainText('Dead', { timeout: 45_000 })
  } finally {
    try {
      docker('kill', container)
    } catch {
      // It was already killed.
    }
  }
})

test('these screens fit on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await signIn(page)
  const { id } = await createClient(page)
  for (const [path, table] of [
    ['/applications', 'Applications'],
    [`/applications/${id}`, 'API keys'],
    ['/workers', 'Workers'],
    ['/audit', 'Audit log'],
  ] as const) {
    await page.goto(path)
    await expect(page.getByRole('table', { name: table })).toBeVisible()
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow, path).toBe(0)
  }
})
